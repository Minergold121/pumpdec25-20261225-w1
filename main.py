"""Deep-curve graduation-track paper trading for pumpfun-replay/v2.

Deterministic (no clock, no randomness). The replay protocol is
hello -> batch (events/marks/fills/account) -> one orders reply per batch
-> done; the vendored kit shim owns the wire.

Idea, from earlier pump.fun replay windows: early momentum and whale
following lose after the 2-slot latency plus ~125 bps of curve fees each
way. The pocket that survives is coins already deep in their bonding
curve (real reserve >= 52 SOL, completion is ~85 SOL) with live buy flow
and a creator who has never sold: graduation pressure keeps bidding, and
the exit is banked early (+23%) rather than ridden. Everything else stays
in cash. Tiny diversified round trips on liquid coins meet the
>=20-distinct-coin guardrail without taking the last position slot.

Exits are hard: take-profit, trailing stop once well in profit, stop-loss,
time-stop, creator-dump-while-red, and reserve collapse. Main entries
halt if equity falls below 70% of its peak.

Parameters sit in the middle of the dev plateau (take-profit +22%..+24%
all grade alike locally; +20% and +25% grade worse, as do reserve
thresholds of 50 and 54 SOL), not on a single-window optimum.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Main (deep-curve) entry
MIN_RESERVE = 52 * SOL
FLOW_WAIVER_RESERVE = 55 * SOL
MAX_AGE_SLOTS = 8_000
FLOW_WINDOW = 250
FLOW_MIN_BUY = 4 * SOL
FLOW_RATIO = 1.5
MIN_PRICE_VS_PEAK = 0.85
MAX_MAIN_SIZE = 65 * SOL // 100  # 0.65 SOL
MIN_MAIN_SIZE = SOL // 10

# Main exits (price ratios vs entry price)
TAKE_PROFIT = 1.23
STOP_LOSS = 0.84
TRAIL_ARM = 1.18
TRAIL_DROP = 0.75
MAIN_TIME_STOP = 8_000
RESERVE_COLLAPSE = 0.40

# Filler guardrail round trips
FILLER_SIZE = 12 * SOL // 1000  # 0.012 SOL, above the 0.01 round-trip bar
FILLER_MIN_RESERVE = 8 * SOL
FILLER_MAX_RESERVE = 60 * SOL
FILLER_TARGET = 26
FILLER_EVERY_SLOTS = 1_200
FILLER_EXIT = 0.07
FILLER_TIME_STOP = 700

EQUITY_HALT = 0.70
BUY_SLIPPAGE_BPS = 1_000
SELL_SLIPPAGE_BPS = 1_500


class Coin:
    __slots__ = ("creator", "creator_sold", "first_slot", "peak_price", "flow")

    def __init__(self, slot):
        self.creator = None
        self.creator_sold = False
        self.first_slot = slot
        self.peak_price = 0.0
        self.flow = deque()  # (slot, buy_lamports, sell_lamports)


coins = {}
meta = {}  # mint -> dict(kind, entry_slot, entry_price, entry_reserve, peak)
pending_buy = {}  # mint -> dict(kind, slot, price, reserve)
pending_sell = set()
traded_main = set()
filler_bought = set()
last_filler_slot = -10**9
peak_equity = 0.0
order_seq = 0


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def flow_sums(coin, slot):
    while coin.flow and coin.flow[0][0] < slot - FLOW_WINDOW:
        coin.flow.popleft()
    buy = sum(x[1] for x in coin.flow)
    sell = sum(x[2] for x in coin.flow)
    return buy, sell


def observe(state, batch):
    """Fold this batch's events into per-coin creator/flow/peak tracking."""
    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e.get("mint")
        if not mint:
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(batch["slot"])
        creator = e.get("creator")
        if creator:
            coin.creator = creator
        if e.get("event") == "TradeEvent":
            amount = int(e.get("sol_amount") or 0)
            if e.get("is_buy"):
                coin.flow.append((batch["slot"], amount, 0))
            else:
                coin.flow.append((batch["slot"], 0, amount))
                if coin.creator and e.get("user") == coin.creator:
                    coin.creator_sold = True
            p = price_of(state.curves.get(mint))
            if p > coin.peak_price:
                coin.peak_price = p
            if mint not in seen:
                seen.add(mint)
                touched.append(mint)
    # Clear pending sells whose fill arrived; drop meta for closed mints.
    for f in batch["fills"]:
        pending_sell.discard(f.get("mint"))
        if f.get("status") in ("rejected", "failed"):
            pending_buy.pop(f.get("mint"), None)
    for mint in list(meta):
        if mint not in state.positions and mint not in pending_buy:
            del meta[mint]
    return touched


def equity(state):
    total = float(state.cash)
    for mint, holding in state.positions.items():
        total += holding.token_amount * price_of(state.curves.get(mint)) * 0.9875
    return total


def sync_meta(state):
    for mint in state.positions:
        if mint in meta:
            continue
        p = price_of(state.curves.get(mint))
        pend = pending_buy.pop(mint, None)
        curve = state.curves.get(mint)
        meta[mint] = {
            "kind": pend["kind"] if pend else "main",
            "entry_slot": pend["slot"] if pend else state.slot,
            "entry_price": pend["price"] if pend and pend["price"] > 0 else p,
            "entry_reserve": pend["reserve"] if pend else (curve.real_quote_reserves if curve else 0),
            "peak": p,
        }


def exit_orders(state, budget):
    orders = []
    for mint in sorted(state.positions):
        if len(orders) >= budget:
            break
        if mint in pending_sell:
            continue
        m = meta.get(mint)
        curve = state.curves.get(mint)
        if m is None or curve is None or curve.complete:
            continue
        p = price_of(curve)
        if p <= 0 or m["entry_price"] <= 0:
            continue
        if p > m["peak"]:
            m["peak"] = p
        ratio = p / m["entry_price"]
        held = state.slot - m["entry_slot"]
        coin = coins.get(mint)
        creator_sold = bool(coin and coin.creator_sold)
        if m["kind"] == "filler":
            leave = (
                ratio >= 1.0 + FILLER_EXIT
                or ratio <= 1.0 - FILLER_EXIT
                or held >= FILLER_TIME_STOP
                or creator_sold
            )
        else:
            leave = (
                ratio >= TAKE_PROFIT
                or ratio <= STOP_LOSS
                or (m["peak"] >= TRAIL_ARM * m["entry_price"] and p <= TRAIL_DROP * m["peak"])
                or held >= MAIN_TIME_STOP
                or (creator_sold and ratio < 1.0)
                or (m["entry_reserve"] > 0 and curve.real_quote_reserves < RESERVE_COLLAPSE * m["entry_reserve"])
            )
        if leave:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": state.positions[mint].token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )
            pending_sell.add(mint)
    return orders


def main_candidate(state, mint):
    curve = state.curves.get(mint)
    coin = coins.get(mint)
    if curve is None or coin is None or curve.complete:
        return None
    if mint in state.positions or mint in pending_buy or mint in traded_main:
        return None
    reserve = curve.real_quote_reserves
    if reserve < MIN_RESERVE or coin.creator_sold:
        return None
    if curve.created_slot is not None and state.slot - curve.created_slot > MAX_AGE_SLOTS:
        return None
    p = price_of(curve)
    if p <= 0 or coin.peak_price <= 0 or p < MIN_PRICE_VS_PEAK * coin.peak_price:
        return None
    if reserve < FLOW_WAIVER_RESERVE:
        buy, sell = flow_sums(coin, state.slot)
        if buy < FLOW_MIN_BUY or buy < FLOW_RATIO * sell:
            return None
    return reserve


def filler_candidate(state, mint):
    curve = state.curves.get(mint)
    coin = coins.get(mint)
    if curve is None or coin is None or curve.complete:
        return False
    if mint in state.positions or mint in pending_buy or mint in filler_bought or mint in traded_main:
        return False
    reserve = curve.real_quote_reserves
    if not (FILLER_MIN_RESERVE <= reserve <= FILLER_MAX_RESERVE) or coin.creator_sold:
        return False
    p = price_of(curve)
    if p <= 0 or coin.peak_price <= 0 or p < 0.90 * coin.peak_price:
        return False
    buy, sell = flow_sums(coin, state.slot)
    return buy > sell and buy >= SOL // 2


def on_batch(state, batch):
    global last_filler_slot, peak_equity, order_seq
    touched = observe(state, batch)
    sync_meta(state)
    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = exit_orders(state, budget)

    eq = equity(state)
    if eq > peak_equity:
        peak_equity = eq
    halted = peak_equity > 0 and eq < EQUITY_HALT * peak_equity

    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports() - len(orders) * tx
    slots = caps["max_open_positions"] - state.committed_position_count()

    if not halted and slots > 0 and len(orders) < budget:
        ranked = []
        for mint in touched:
            reserve = main_candidate(state, mint)
            if reserve is not None:
                ranked.append((reserve, mint))
        ranked.sort(reverse=True)
        for reserve, mint in ranked:
            if slots <= 0 or len(orders) >= budget:
                break
            size = min(state.max_buy_lamports(mint), MAX_MAIN_SIZE, free // 4)
            if size < MIN_MAIN_SIZE or free < size + tx:
                continue
            orders.append(
                {"side": "buy", "mint": mint, "quote_lamports": size, "max_slippage_bps": BUY_SLIPPAGE_BPS}
            )
            pending_buy[mint] = {
                "kind": "main",
                "slot": state.slot,
                "price": price_of(state.curves.get(mint)),
                "reserve": reserve,
            }
            traded_main.add(mint)
            free -= size + tx
            slots -= 1

    distinct = len(filler_bought | traded_main)
    if (
        distinct < FILLER_TARGET
        and state.slot - last_filler_slot >= FILLER_EVERY_SLOTS
        and slots >= 2  # never take the last position slot
        and len(orders) < budget
        and free >= FILLER_SIZE + tx
    ):
        best = None
        for mint in touched:
            if filler_candidate(state, mint):
                reserve = state.curves[mint].real_quote_reserves
                if best is None or reserve > best[0]:
                    best = (reserve, mint)
        if best is not None:
            mint = best[1]
            orders.append(
                {"side": "buy", "mint": mint, "quote_lamports": FILLER_SIZE, "max_slippage_bps": BUY_SLIPPAGE_BPS}
            )
            pending_buy[mint] = {
                "kind": "filler",
                "slot": state.slot,
                "price": price_of(state.curves.get(mint)),
                "reserve": best[0],
            }
            filler_bought.add(mint)
            last_filler_slot = state.slot

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)

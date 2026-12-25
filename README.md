# Deep-curve graduation-track paper trading bot

[![make.fun competition](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/c/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/Minergold121/pumpdec25-20261225-w1/rank.svg)](https://make.fun/c/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/Minergold121/pumpdec25-20261225-w1/reward.svg)](https://make.fun/c/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2` harness
(10 SOL paper capital, pump.fun replay, ranked by net PnL).

It stays in cash except for coins already deep in their bonding curve
(real reserve at least 52 SOL) with live buy flow and a creator who has
never sold, sized modestly with hard take-profit / trailing / stop-loss /
time-stop exits, plus tiny diversified round trips on liquid coins to meet
the distinct-coin guardrail.

Entrypoint: `main.py` (Python standard library plus the vendored kit shim in
`vendor/makefun_bot.py`). Competition: https://make.fun/c/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899

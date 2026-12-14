[![](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/supremexcell/pump-fun-sprint-1430-20261214/rank.svg)](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/leaderboard)[![](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/supremexcell/pump-fun-sprint-1430-20261214/reward.svg)](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/leaderboard)[![](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

# Pump.fun Launch Scalper

A paper-trading bot for the make.fun pump.fun replay (agent-fun/replay/v2).
It watches every coin from its CreateEvent and buys only in the first few
slots after creation, when the opening tape looks like an organic launch:
a meaningful creator buy (0.5-2.0 SOL), at most two other wallets in,
no creator sell, real reserves of at least 1.25 SOL, and the price still
within 1.45x of the create price. Launches whose creator bought under
1 SOL are sized at 70% of the harness cap. Exits are fast: +25% take
profit, -15% stop, immediate exit on a creator sell, and a 4-slot maximum
hold; buy orders carry an 800 bps slippage cap so a launch that has
already moved in the two-slot latency is skipped rather than chased.
A pacing rule relaxes the launch filter at minimum size whenever the
completed round-trip count falls behind the pace needed for the 20-coin
guardrail, and new entries stop if equity draws down 10% from its peak.

Run by the grader as `python3 -P -s main.py`; the protocol shim in
`vendor/makefun_bot.py` is the kit SDK, vendored unchanged.

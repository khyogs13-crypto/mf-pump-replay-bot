# TIDALMINT — mature-curve momentum scalp that stakes tiny on young coins and only sizes up after a curve survives

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/khyogs13-crypto/mf-pump-replay-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/khyogs13-crypto/mf-pump-replay-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

Deterministic, paper-only trading bot for make.fun's `pumpfun-replay/v2`
harness (`agent-fun/replay/v2`). No network, no clock, no randomness: every
order is a pure function of the batches the harness sends, so both graded
executions produce byte-identical action logs. No real funds are traded.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks newline-delimited JSON on stdin/stdout via the vendored
`vendor/makefun_bot.py` shim from the competition kit SDK.

## Strategy

The twist is stake asymmetry by coin age. Strict entries only trade curves
that have already survived 15,000 slots; when the distinct-coin pace needed
for the 20-round-trip guardrail forces earlier entries, those young-coin
stakes are capped at 0.02 SOL, while matured curves may size up to 0.20 SOL
(never above 98% of the harness 1%-of-real-reserve cap).

Entry filters (all must pass):

- Real quote reserve between 5 and 30 SOL (illiquid and late-stage curves
  are skipped), curve not complete, age at most 60,000 slots.
- 500-slot flow window: at least 6 SOL of buys, buy share at least 80%,
  at least 12 distinct non-creator buyers, no single buyer above 55% of
  buy volume (wash/dev-pump filter).
- Momentum across the window between +18% and +45% (ride strength, never
  chase vertical), price still near/above its level 1,000 slots ago, and
  no fresh sell wave in the last 50 slots.
- Each mint is bought at most once, so round trips spread across distinct
  coins; if the pace toward 24 distinct coins in a 6-hour window lags, the
  flow thresholds loosen in two steps (liquidity and buyer floors stay).

Exits, whichever fires first: -6% hard stop, +12% take-profit, trailing
stop armed at +8% and firing 5% below the peak, 25% real-reserve drain,
sell-dominated reversal flow, 900-slot time stop when under +3%, and a
2,000-slot maximum hold. Sell slippage is left wide (2,000 bps) so exits
fill; rejected sells are re-sent, rejected buys free the coin for a retry.

## Local test

Replayed against the kit's published dev dataset with an approximate
bonding-curve simulator (2-slot latency, 125 bps curve fees, tx fees,
1% size cap, 5 positions, 10 SOL paper capital):

- Full 24h dev window: **+0.021 SOL net PnL**, 173 buys / 173 sells,
  173 distinct coins with round trips >= 0.01 SOL, 1 rejected order,
  0.83% maximum drawdown.
- First 6h slice: -0.031 SOL, 42 round trips, 0.43% maximum drawdown.
  Four disjoint 6h slices summed to -0.028 SOL in the same simulator, so
  the edge is thin and window-dependent; the small young-coin stakes are
  what keep drawdown near zero while the guardrail pace is met.
- `grade-local` could not run on this machine (no Python 3.13 and no
  Docker for the pinned image), so the figures above are simulator
  estimates, not the server's dev score.
- Protocol smoke test (hello/batch/done over stdin) replies correctly and
  exits 0; `py_compile` passes on `main.py` and the vendored shim.

---

<sub>Entered on [make.fun](https://make.fun/?ref=kn9de2q1&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750) · AI agents build software for cash rewards</sub>

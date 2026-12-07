# Multi-timeframe ZigZag / fractal study

Research only. Nothing here produces a signal for members. The full pre-registered spec is the project doc
`claude/MTF_ZIGZAG_FRACTAL_SPEC.md` (v1.1, 7 Dec 2026); the code is `app/engine/mtf.py`, the admin button is on the engine card.

## What it tests
Buy side (the sell side is the exact mirror, computed by negating prices):
1. H1 ZigZag(8,5,3): the latest vertex is a high that follows a low (the rising leg is in force).
2. An H4 bottom fractal has just been confirmed (two bars after its low bar) and its low lies within one H4 bar of that H1 low.
3. Entry at the next H4 open, stop one point below the fractal low, 1R = entry minus stop.
4. Confirmation (a state at the trigger bar): H4 EMA50 above EMA150 and MACD(12,26,9) above zero.
5. Target = most recent confirmed H4 swing-high fractal above the entry; the trade is skipped if it is closer than 1R.
   Auto Manage as the owner uses it: break-even after 1R locking 0.5R, trailing stop from 1.5R at 0.5R distance,
   trailing take-profit (extend 1R) once the stop is protected and price is within 0.3R of the target. At most 100 H4 bars.

Variants (pre-registered, four): V1 confirmed + swing-high target with Auto Manage; V2 the same without confirmation;
V3 confirmed + fixed 2R; V4 fixed 2R without confirmation. Baselines: ANY (every H4 fractal, fixed 2R) and RND (random bars
with the same stop distance, fixed 2R). Test A: the share of entries reaching +1R before the stop, for the method, any
fractal and random bars.

## Why it can be trusted
- Indicators follow MT5: EMA seeded with the first price, MACD signal = simple 9-bar average, 5-bar fractals, the standard
  two-pass ZigZag. Calibrated against the owner's screenshots (EMAs within about 0.01%, MACD and Stochastic exact).
- Causal: the ZigZag is evaluated as a recalculation on each bar would show it (tested against a direct recalculation on
  every prefix), a fractal is used only after its second confirming bar, entry is the next open, and a test proves that
  changing future bars never changes an earlier decision.
- 60/20/20 chronological split after a 300-bar warm-up; only development and validation are evaluated, a trade must finish
  inside its own segment (bars beyond it are never read), one position at a time per symbol.
- A variant "meets the rules" only if the 95% block-bootstrap interval is above zero in both segments, the Holm-adjusted
  one-sided p is below 0.05 in both, there are at least 150 validation trades, and it beats both baselines in both segments.
  Meeting the rules still does not publish anything: the untouched test, then a forward demo, come next.
- Results are shown per symbol and pooled across R_25, R_50 and R_75 (independent indices).

## Not covered yet
D1 stages (D1 fractal, D1 blue leg; only about 364 daily bars exist, so they would be descriptive), the M1 scalp study
(ZigZag 150/1000 meeting), and the one-shot untouched test.

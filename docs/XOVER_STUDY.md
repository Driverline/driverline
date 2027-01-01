# EMA crossover study (pre-registered)

Question: do simple EMA crossover trades, held from one crossover to the next with no stop-loss and no take-profit, have an edge on R_25, R_50, R_75 and stpRNG?

## Systems
- Long (swing/day): EMA 50 / EMA 150 on M15, H1, H4.
- Short (scalp): EMA 10 / EMA 21 on M1, M5, M15. M15 is built from complete M5 buckets.

## Trades
- Signal on a closed bar; entry at the next bar's open; exit at the open after the next opposite crossover (always in the market, flipping).
- Result in ATR(14) units at the signal bar. Costs are shown as sensitivity (0.05 and 0.10 ATR per trade).
- Warm-up max(300, 4 x slow). Chronological 60/20/20 split; only development and validation are used. The untouched test segment is never read. A trade must start and finish inside its segment.

## Stage 1 (no stops/targets)
Per config, per symbol and pooled: n, average ATR, 95% block-bootstrap interval, win rate, average win/loss, profit factor, buys vs sells, versus random entries of the same side and duration. MAE/MFE of winners and losers are summarised.

## Stage 2 (stops and targets read from stage 1)
Fixed grid, stops {none,1,1.5,2,3,4} ATR x targets {none,1,2,3,4,6} ATR. The best cell (n>=30, excluding no-stop/no-target) is chosen on development only and then shown on validation next to the no-stop version. Stops and targets cannot create an edge on a price with no drift; they only reshape the distribution.

## Rules to count as a candidate
95% interval above 0 in both segments, Holm-adjusted p<0.05 in both, at least 150 validation trades, beats random baseline. Only then: untouched test once, then a forward demo. Nothing is published to members otherwise.

## Data needed
H1/H4: already stored. M5/M1: run "Download M5 and M1 for the scalp study" (needs the scalp-data patch). Missing series are reported, never guessed. H4 produces few trades and is descriptive only.

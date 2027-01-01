# Signal edge filter

Status: on by default. Switch off with `DRIVERLINE_FEED_CONFIG='{"edge_filter": false}'` (restart/redeploy to apply).

## Why
Review of 29,801 closed signals (8 Oct to 6 Dec 2026), break-even hit rate 34.4% at a 2R target:
- Scalp range breakout on Boom/Crash WITH the index drift (Boom sell, Crash buy): 6,620 signals, 46.9% hit, +0.38R, positive in all 10 weeks.
  Deduped to one per instrument, direction and 2 hours: 1,402 signals, 46.2%, +0.36R.
- Same setup AGAINST the drift (Boom buy, Crash sell): 2,823 signals, 28.3% hit, -0.15R.
- Scalp range breakout on Volatility, Jump and Step: about 30% hit, about zero or negative.
- Swing squeeze breakout on synthetic indices: negative.

## What it does (`edge_allowed` in `app/signal_feed.py`)
New signals are NOT published for:
- scalp range breakout on Volatility, Jump or Step indices, and against the drift on Boom/Crash (Boom buy, Crash sell);
- swing squeeze breakout on any synthetic index.
Boom/Crash scalp range breakout signals in the drift direction carry the note "Trades with this index's drift...".
Not touched: forex and gold, the validated gold H4 strategy, and the other setups (day range reversal, day range breakout, EMA pullback,
day squeeze breakout), whose evidence is thin or mixed. AutoTrading, push and Telegram alerts follow the feed, so they see the same cut.
Open signals keep being tracked and closed. History in `signals` is unchanged. No schema change.

## Expect
Far fewer signals: the review period averaged about 500 a day, and about 110 a day were with-drift Boom/Crash scalps (the rest of the feed, mainly day setups, is as before). With-drift signals still lose
about 53% of the time (long losing runs of 14 to 29 signals happened among overlapping signals). Two months in one market regime:
watch the track record and switch the filter off if the edge disappears.

## Rollback
Set `"edge_filter": false` in `DRIVERLINE_FEED_CONFIG` (or revert the commit). Nothing else depends on it.

## Tests
`python3 tests/test_signal_edge.py`

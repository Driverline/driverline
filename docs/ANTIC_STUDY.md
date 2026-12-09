# Pivot anticipation study

Pre-registered test of the owner's idea: a ZigZag 150 / ZigZag 8/5/3 "meeting" pivot is only known many bars after it happens, so can an
oscillator reading anticipate it well enough to enter before it forms, with a capped loss if it does not?

Spec (v1.1, incl. the revision and why): project doc `PIVOT_ANTICIPATION_SPEC.md`. Code: `app/engine/antic.py`.
Admin: Engine page, "Run the pivot anticipation study" (`POST /api/admin/engine/antic`). Research only; it produces no signal.

* Stage 0: hindsight ceiling (buy the exact meeting low, sell the exact meeting high). Not evidence.
* Stage 1: eight causal readings; an event is the bar a reading enters its lowest-20% band (cut-off from development). Score = share of
  events followed by a meeting pivot within 12 bars minus the share for the control (the first new 150-bar extreme, no oscillator).
  The control is needed because a final ZigZag 150 low is by definition the low of a big swing, so any "stretched" reading is near one.
  Holm over 8 readings x {R_50, R_25, POOLED_R}; both segments, at least 150 validation events.
* Stage 2: trades from each trigger (48-bar limit, ATR stop/target grid chosen on development only), random baseline, and how far price
  fell before the pivot printed (answers "how wide a stop survives").
* Tests: `tests/test_antic.py`, `test_pivot_anticipation_study_job_runs_on_stored_m5` in `tests/test_engine.py`.

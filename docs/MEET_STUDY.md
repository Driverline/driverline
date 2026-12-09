# ZigZag / EMA meeting study

Pre-registered test of the owner's observation: at a low (high) where ZigZag 8/5/3 and ZigZag 150 show the same vertex, an EMA 10/21
up (down) cross follows within a short time and begins a trend that lasts until the next meeting point.

Spec and pre-registration: project doc `ZZ_EMA_MEETING_SPEC.md` (written before any result was computed). Code: `app/engine/meet.py`.
Admin: Engine page, "Run the ZigZag/EMA meeting study" (`POST /api/admin/engine/meet`). Research only; it produces no signal.

* Data: stored M5 candles per symbol (R_50 and R_25 main, R_75 and stpRNG replication), loaded one symbol at a time.
* Causal: ZigZag vertices are those an MT5 chart shows with bar t as the newest; a cross is known at the close of t; entry at the open of t+1.
* Cells: ALL, Z8, Z150, MEET0 (same bar), MEET3 (within 3 bars) x exits E1 (flip at the next opposite meeting signal, primary)
  and E2 (next opposite EMA cross). Window 12 bars after the pivot.
* Stage 1: no stop or take-profit, result in ATR(14) units. Stage 2: ATR grid plus stops beyond the pivot extreme (buffer 0 / 0.5 ATR,
  targets 1R/2R/3R), the cell chosen on development only and measured once on validation.
* Rules: 95% block-bootstrap interval above zero in development and validation, Holm p < 0.05 in both, at least 150 validation trades,
  better than random entries. Untouched test is never read.
* Observation block (hindsight allowed, not tradable): share of ZigZag 150 pivots followed by a cross, versus random bars; how late the
  pivot is shown; fractal on the pivot.
* Tests: `tests/test_meet.py`, `test_zigzag_ema_meeting_study_job_runs_on_stored_m5` in `tests/test_engine.py`.
* Scale: 4 x 105k M5 bars runs in about 20 s and 175 MB peak.

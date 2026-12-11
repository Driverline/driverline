# SQE-Lite: tick recorder that needs no VPS

Replaces the Windows-VPS step 0 of the SQE plan for the owner who has no VPS or laptop (11 Dec 2026). Same rules: additive, isolated, research only,
off by default, admin only, no trading, nothing for ordinary users, no use of the MT5 EA infrastructure.

* Source: Deriv's own tick feed (`ticks_history`, the same call the app already uses). Not MT5: no broker bid/ask spread and no MT5 tick flags.
* Storage: `sqe_tick_chunks` (one row per symbol and UTC hour: zig-zag varint steps in zlib in base64, about 5 KB per hour for a 1-second symbol,
  checksummed) and `sqe_collect_log`. Both are created by the app on first use (`CREATE TABLE IF NOT EXISTS`). Rollback: stop using it; drop the two tables.
* Recording: a round asks Deriv for the ticks after the last stored one (first round: the last 24 hours). Deriv served 24 hours of ticks in the earlier download (further back is untested, so a
  request never asks for more than 48 hours). A restart or a short sleep loses nothing; whatever Deriv no longer has shows up as missing hours or a logged gap.
* Automatic loop: only when `DRIVERLINE_SQE_LITE=1` on Render. Optional: `DRIVERLINE_SQE_SYMBOLS` (default `R_50`, at most 4, comma separated Deriv codes),
  `DRIVERLINE_SQE_INTERVAL` (seconds, default 600, minimum 120), `DRIVERLINE_SQE_MAX_MB` (default 80; recording stops at the cap and says so).
* Admin: Engine page, "SQE-Lite tick recorder": totals, hours spanned, missing hours, holes over 2 minutes, last round, and a check that
  one-minute candles rebuilt from the ticks match the candles already stored from Deriv. "Record ticks now" works with the automatic loop off.
* Read back for studies: `sqe_lite.load(symbol, start, end)` returns (times, prices).
* Tests: `tests/test_sqe_lite.py` (9), `test_sqe_lite_records_ticks_resumes_and_respects_its_cap` in `tests/test_engine.py`.
* Free-plan notes: Supabase free is 500 MB (the database was 209 MB on 11 Dec); one symbol is about 45 MB per year at 2-second ticks and about 90 MB at 1-second ticks.

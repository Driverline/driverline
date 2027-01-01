# TradeLens Trading Simulator — Phase 1 Completion Status

**Status:** Phase 1 code work is complete. External items (real licensed data, production resources,
production-sized load check, independent penetration test) are still open. Recorded on 2026-12-19.

## Done

| Item | Evidence |
|---|---|
| Phase 0 audit and decisions | Approved 2026-12-16 (`docs/SIMULATOR_PHASE_0_AUDIT.md`). |
| Phase 1 core application | Independent FastAPI backend, React terminal, PostgreSQL schema, replay cursor, basic execution, risk engine, sessions, dataset import. Backend tests pass. |
| TradeLens SSO bridge | Flag-gated bridge in `app/simulator_sso.py`. Verified on staging on 2026-12-19, including full sign-in, nonce row, state mismatch, wrong key, and rollback (`docs/SIMULATOR_SSO_STAGING_PLAN.md`). Both flags are off after the drill. |
| Tick replay | New `sim_market_ticks` table and dataset tick columns (Alembic revision `c7a1e5d2b9f4`). Immutable tick import through `scripts/import_ticks.py` and `POST /api/admin/datasets/ticks/import`. Ticks are attached to a non-sample dataset version and validated for order, duplicates, tick size, and dataset window. When a released bar has ticks, pending orders, trailing stops, stop loss, and take profit use the tick sequence. Bars without ticks keep the conservative OHLC stop-first rule. Ticks and quotes stay hidden until their bar is released. `GET /api/sessions/{id}/ticks` returns only released ticks. |
| Tick replay tests | `simulator/backend/tests/test_tick_replay.py` covers tick CSV parsing, validation, checksum and immutability, tick-order TP before SL, tick trailing stop, future tick not triggering early, and API future-leak guard. |
| Migration check | `alembic upgrade head`, `alembic downgrade base`, and `alembic upgrade head` passed on a fresh SQLite database. |
| Tick replay performance | `scripts/load_ticks.py --bars 2880 --ticks-per-bar 60` on temporary local SQLite with 1 open position: `processed_bars=2880 processed_ticks=172800 elapsed=2.913s ticks_per_sec=59313.5 bars_per_sec=988.6`. The tick loop keeps positions, pending orders, and the account in memory; it loads ticks in one query per advance. Trade events and the end of a tick batch flush once, not per tick. Mixed datasets flush before an OHLC bar and reload tick state before the next tick bar. |
| Replay load smoke check | `scripts/load_replay.py --bars 2880` on local SQLite: `processed=2880 bars elapsed=4.010s bars_per_sec=718.2`. This is a local smoke check, not a production capacity result. |

## Still open (external or owner action)

1. **Real data, licensing, and instrument spec approval**
   - Choose the candle and tick data source for `v10` and `eurusd`.
   - Complete licence review before any import.
   - Owner approves the pilot trading specifications (tick size, contract size, margin, spread, swaps).
     Current specs are labelled simulator policy, not broker contract specifications.
   - Import approved data with `scripts/import_dataset.py`, then attach ticks with
     `scripts/import_ticks.py` if licensed tick data exists.
2. **Production deployment**
   - Create a separate production Render web service, PostgreSQL database, and S3-compatible archive
     bucket. Do not reuse the test database (free Render databases expire after 30 days).
   - Run `alembic upgrade head` with a migration role and set `SIM_AUTO_CREATE_TABLES=0`,
     `SIM_AUTO_SEED=0`, `SIM_DEV_AUTH=0`, `SIM_ENVIRONMENT=production`, `SIM_COOKIE_SECURE=1`.
   - Generate a new production Ed25519 key pair. Keep private and public keys in Render env settings
     only. Owner must approve the production TradeLens SSO change before `SIMULATOR_SSO=1` is set on
     production TradeLens.
   - Re-run the SSO checks from `docs/SIMULATOR_SSO_STAGING_PLAN.md` against the production hosts, then
     leave both flags off until launch approval.
3. **Production-sized load check**
   - Run `scripts/load_replay.py` and multi-session checks against production-sized service and
     database. Record results and set session limits.
4. **Independent penetration test**
   - Third-party scope: sign-in and sessions, admin upload, CSV and tick import, data isolation, and
     future-data guards. Record findings, fixes, and rollback steps.

## Commands

```bash
cd simulator/backend
.venv/bin/pytest -q
.venv/bin/python scripts/load_replay.py --bars 2880          # local smoke check
.venv/bin/python scripts/import_ticks.py --instrument eurusd --timeframe M1 \
  --version <dataset-version> --file <ticks.csv>
SIM_DATABASE_URL=... .venv/bin/alembic upgrade head
```

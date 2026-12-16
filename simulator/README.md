# TradeLens Trading Simulator — Phase 1 foundation

Independent simulator application. It does not share the TradeLens database, secrets, browser session,
or deployment. Phase 1 has started after approval of the Phase 0 audit and Section 13.4 decisions.

Status: **first Phase 1 vertical slice**. It is runnable and tested, but it is not the full Phase 1 scope.
See "What is not in this slice yet" below.

## What is in this slice

- **Independent backend** in `backend/`: FastAPI, SQLAlchemy 2, Alembic, Pydantic.
- **Independent frontend** in `frontend/`: React + TypeScript + Vite, TradingView Lightweight Charts.
- **Separate storage**: SQLite for local development, PostgreSQL for deployment. No connection to the
  TradeLens/Supabase database.
- **Pinned catalogue**: `backend/app/catalogue/pinned_catalogue.json` holds all 30 TradeLens mappings
  from commit `ec995e7` with a checksum. A test reconciles it against `app/config.py`.
- **Narrow pilot set**: `v10` (Volatility 10, Deriv `R_10`, synthetic) and `eurusd` (Deriv `frxEURUSD`,
  forex). Only these two are active and tradable.
- **Server-authoritative clock**: running / paused / finished, rate change, finish, auto-stop at the end
  of the dataset, append-only clock events, idempotent requests.
- **Cursor-based replay**: only bars whose close time is at or before the simulated time are returned by
  the API, chart, and WebSocket stream. Future data is not sent and then hidden.
- **Basic execution**: market, buy/sell limit, buy/sell stop, stop loss, take profit, trailing stop,
  partial and full close, commission hook, margin check, conservative OHLC stop-first rule, ambiguous
  outcome flag, idempotency keys.
- **Risk engine**: mandatory stop loss, risk per trade, daily loss, drawdown, max open positions, max
  position size, max exposure, minimum risk/reward. Blocking rules reject the order; warn/penalise rules
  allow it and record an event. Defaults: 2% risk, 5% daily loss, 10% drawdown.
- **Simulator-owned sessions**: opaque session cookie stored hashed, server-side revocation on logout,
  roles (`student`, `trader`, `instructor`, `admin`), ownership checks.
- **TradeLens SSO bridge behind a feature flag**: additive route in `app/simulator_sso.py`, off unless
  `SIMULATOR_SSO=1`. Ed25519 short-lived assertion, one-time `jti`, allow-listed callback, POST form
  handoff, simulator-owned session. Existing TradeLens login logic and tables are unchanged.
- **Local demo sign-in behind a flag**: `SIM_DEV_AUTH=1` only. It is off by default.
- **Dataset import and validation**: command-line importer for the two pilot instruments. It validates
  OHLC rows, stores immutable dataset versions with a SHA-256 checksum, and refuses partial writes.
  Imported future bars stay hidden from sessions until their close time is reached.
- **Fail-closed production settings**: demo login and SSO are off by default. Production refuses
  `SIM_DEV_AUTH=1` and requires a key, HTTPS URLs, and a secure cookie if SSO is enabled.
- **Tests**:
  - `backend/tests/`: 41 tests for catalogue, dataset import and versioning, market-closure gaps, future-bar release guards,
    production settings, replay cursor, clock, execution, risk, API, WebSocket, SSO.
  - `tests/test_simulator_sso.py` (repository root): bridge flag off/on, allow-list, signed-out redirect,
    assertion verification, key-misconfiguration response.

## Pilot instrument set and limits

The pilot identity is verified: each key, Deriv code, display name, and market class matches the pinned
TradeLens catalogue commit. The **trading specification values are simulation policy, not confirmed
broker contract specifications**. They are labelled that way in the API and UI. Review them before any
production or accredited use.

The demo dataset is **generated sample data, not historical market data**. It is labelled `SAMPLE` in the
UI for every session. The simulator seeds 2,880 M1 bars (2 days) for each pilot instrument on local
startup. Live Deriv symbol availability, historical depth, tick data, licensing, and real broker specs
were not verified in this environment.

## Run locally

Backend:

```bash
cd simulator/backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Frontend (separate terminal):

```bash
cd simulator/frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api` and `/ws` to port 8000.

To serve the built frontend from FastAPI on one port:

```bash
cd simulator/frontend && npm run build
cd ../backend && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 3002
```

Then open `http://localhost:3002`.

## Import a real dataset

Real historical data is not bundled. Import validated OHLC candles for either pilot instrument
(`v10` or `eurusd`) with the command-line importer:

```bash
cd simulator/backend
.venv/bin/python scripts/import_dataset.py \
  --instrument eurusd \
  --timeframe M1 \
  --version deriv-eurusd-2025-01 \
  --source-type deriv_history \
  --source-label "Deriv EURUSD M1 export" \
  --file /path/to/eurusd_m1.csv
```

The CSV needs columns `open_time` (or `timestamp`, `time`, or `date`), `open`, `high`, `low`,
and `close`. Timestamps must include a timezone in ISO 8601 form, or use Unix seconds.
Example:

```csv
open_time,open,high,low,close
2025-01-01T00:00:00Z,1.08500,1.08550,1.08450,1.08520
```

Validation is all-or-nothing. The importer rejects empty files, unknown or non-pilot instruments,
unsupported timeframes, non-positive or non-finite prices, invalid OHLC relations, prices not
aligned to the instrument tick size, timestamps not on the timeframe boundary, out-of-order or
duplicate rows, and gaps during open market hours. A failed import writes no dataset rows.

Market-closed gaps are skipped only when the whole gap falls inside one closure window in the
explicit per-instrument calendar at
`backend/app/catalogue/closure_calendar.json`. All times are UTC. The calendar is a simulator
validation policy, not a broker-confirmed trading calendar; review and edit it before importing
data for a date range.

Current calendar entries:

- `eurusd` has a weekly forex weekend closure from Friday 21:00 UTC to Monday 00:00 UTC. It also
  has one-time holiday closures for Christmas Day 2025 (25 December 2025) and New Year's Day 2026
  (1 January 2026). These holiday windows are documented examples, not broker-confirmed hours.
- `v10` has no closure windows, so all gaps are rejected for it.

A gap must fit fully inside a single closure window. A gap for `eurusd` during an unlisted holiday,
or a gap that starts before or ends after a listed window, is rejected.

Each dataset has a version that is unique and immutable per instrument and timeframe. Re-importing
an existing version fails; use a new version name instead. The stored checksum is the SHA-256 hash
of the canonical UTC OHLC rows. Pass `--checksum <sha256>` to verify an expected checksum before
insertion. Existing sessions keep the dataset they started with; new sessions use the newest valid
dataset. Only bars whose close time is at or before the simulation clock are released.

The importer records `source_type` and `source_label` as supplied. It cannot verify that data is
licensed or correct at the source; that remains an operator and owner review task.

## Tests

```bash
cd simulator/backend && .venv/bin/pytest -q
cd simulator/frontend && npm run build
# from the repository root, using the backend virtual environment:
simulator/backend/.venv/bin/python tests/test_simulator_sso.py
```

## Production notes

Set at least:

```text
SIM_ENVIRONMENT=production
SIM_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/<database>
SIM_AUTO_CREATE_TABLES=0
SIM_AUTO_SEED=0
SIM_DEV_AUTH=0
SIM_SSO_ENABLED=0
SIM_COOKIE_SECURE=1
```

Production fails closed. When `SIM_ENVIRONMENT=production`, the app refuses to start with
`SIM_DEV_AUTH=1`. Demo login and SSO are off when unset. If SSO is enabled in production, the
public key must be set, both SSO URLs must use `https://`, and `SIM_COOKIE_SECURE=1` is required.

Keep the database URL and all keys in the host secret store, never in the browser build or repository.

Run migrations as a separate migration role before starting the service:

```bash
cd simulator/backend
SIM_DATABASE_URL=... .venv/bin/alembic upgrade head
```

Use a separate PostgreSQL database/project, separate runtime and migration roles, and a separate
S3-compatible bucket for large datasets and reports when ingestion is added. Keep runtime DDL off.

### Enabling the TradeLens SSO bridge later

TradeLens side (existing app, separate deployment):

```text
SIMULATOR_SSO=1
SIMULATOR_SSO_RETURN_TO=https://<simulator-host>/api/auth/sso/callback
SIMULATOR_SSO_PRIVATE_KEY=<Ed25519 private key PEM>
SIMULATOR_SSO_ISSUER=tradelens
SIMULATOR_SSO_AUDIENCE=tradelens-simulator
SIMULATOR_SSO_KID=tradelens-simulator-1
```

Simulator side:

```text
SIM_SSO_ENABLED=1
SIM_SSO_PUBLIC_KEY=<matching Ed25519 public key PEM>
SIM_SSO_AUTHORIZE_URL=https://tradelens360ai.live/simulator/sso/start
SIM_SSO_CALLBACK_URL=https://<simulator-host>/api/auth/sso/callback
SIM_SSO_ISSUER=tradelens
SIM_SSO_AUDIENCE=tradelens-simulator
```

Keep both sides off until staging is verified. Rollback: set `SIMULATOR_SSO=0` (route returns 404) and
set `SIM_SSO_ENABLED=0` on the simulator. Existing simulator sessions expire normally. The bridge does
not support returning to an arbitrary TradeLens page after login because `login.html` has no `next`
handling; a signed-out user is sent to `/login.html` and retries from the simulator.

The optional back-channel revocation endpoint and read-only TradeLens catalogue endpoint from Phase 0
are not built. The simulator relies on short simulator sessions, logout revocation, and simulator-side
account status. The catalogue is a pinned export with a reconciliation test.

## Deploy a public test instance on Render

The repository includes `render.yaml` for a separate test deployment:

- one free Render web service named `tradelens-simulator-test`, built from `simulator/Dockerfile`;
- one separate free Render PostgreSQL database named `tradelens-simulator-db`.

No Supabase project is needed for the test deployment. Do not point it at the TradeLens database or
the TradeLens Render service.

Steps:

1. Merge the simulator branch into the repository default branch, or select the branch in Render.
2. In the Render dashboard, choose **New → Blueprint**, select `Driverline/driverline`, and apply
   the Blueprint. Render creates the database and web service and builds the Docker image.
3. Wait for the deploy to finish. Open the web service URL and use **Enter demo workspace**.

The test Blueprint sets `SIM_ENVIRONMENT=test`, `SIM_DEV_AUTH=1`, and `SIM_COOKIE_SECURE=1`. Demo
login is enabled only because this is a public test environment, not production. The database stores
only simulator data and starts with the generated sample datasets. The free Render web service can
sleep after inactivity, so the first page load may be slow. Delete the Blueprint resources when the
test is done.

For production, do not enable demo login. Use `SIM_ENVIRONMENT=production`, `SIM_DEV_AUTH=0`, and the
SSO or another approved sign-in method. Use separate production resources and secrets.

## What is not in this slice yet

Still needed to complete Phase 1:

- Admin upload UI/API for datasets; import currently runs through the command-line script. Tick
  replay is not present, and startup still seeds clearly labelled sample datasets when the database
  has no instruments.
- Real historical data licensing, actual dataset acquisition, and review of pilot specifications by
  the owner.
- Full indicator set, drawing tools, multi-pane layouts, and higher-timeframe aggregation.
- Complete instrument adapter review, swap schedules, and tick-level execution. Conservative OHLC only.
- Production deployment manifests, S3-compatible storage wiring, CI, load tests for the clock/replay
  path, and a security review.
- The rest of the Phases 2–5 scope (classroom, assignments, grading, scenarios, AI coaching).

No existing TradeLens authentication, subscription, payment, invite-code, token-balance,
trading-analysis, Supabase, or Render configuration was changed. The only TradeLens code changes are
the new `app/simulator_sso.py` module and one additive route registration in `app/main.py`.

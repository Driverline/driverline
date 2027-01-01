# TradeLens Trading Simulator — Phase 0 Audit and Architecture Proposal

**Status:** Phase 0 approved on 16 December 2026. Phase 1 has started with a narrow pilot set; see `simulator/README.md` for the current implementation status.

**Date:** 16 December 2026

**Repository reviewed:** `Driverline/driverline`, branch `main`, commit `ec995e7` (15 December 2026).

**Scope:** audit and design only. No simulator code was built. No existing TradeLens application code, database, deployment, authentication, payment, subscription, invite-code, token, or analysis logic was changed.

**Approval gate:** Phase 1 must not start until the decisions in Section 13 are approved.

---

## 1. Executive summary

1. The existing product is a production Python web application branded **TradeLens**. The repository and Python package use the older internal name `driverline`. The documented public domain is `tradelens360ai.live`.
2. It is a **Starlette** application served by Uvicorn, with **server-rendered static HTML pages and vanilla JavaScript**. It is not React, Next.js, FastAPI, SQLAlchemy, or Alembic.
3. It uses a small custom database layer (`app/dbx.py`). Local use is SQLite. Deployment documentation describes PostgreSQL on Supabase through `DATABASE_URL`. Tables are created by application code on first use, with SQL files in `migrations/` as manual mirrors, not an automatic migration framework.
4. Authentication is a first-party email/password system with invite codes and a 30-day HMAC-signed cookie named `dl_session`. There is **no OpenID Connect, OAuth 2.0 identity provider, or short-lived SSO handoff** for TradeLens users. TradeLens Connect has a separate short-lived Bearer token, but that token is for the Telegram Mini App, not a general SSO service.
5. The current instrument catalogue is a static Python dictionary in `app/config.py`: **30 instruments** (22 Deriv synthetic indices and 8 forex/gold instruments). It holds the TradeLens key, Deriv symbol code, display name, market class, and assumed backtest spreads. It does **not** hold complete tradable contract specifications.
6. Existing data assets are useful but not sufficient for the requested simulator on their own. The repository contains Deriv candle download code, a research candle store, and an optional compressed tick recorder. The documented Deriv tick depth is about 24 hours; candle history is limited (about one year for D1/H4 according to project documentation). Long-range tick replay needs new data collection or licensed data.
7. There is no existing classroom, assignment, grading, or student-assessment module. The existing `academy` module only tags a cohort of students and gives a few service benefits. It has no classes, assignments, submissions, or grades.
8. The existing **WorldStreet Mastery Academy** is a partner cohort tag, not a full learning-management system. The simulator must keep its classroom and assessment data separate.
9. The correct delivery shape is an **independent simulator application** with its own frontend, backend, database, storage, secrets, and deployment. The only planned production integration is a narrow SSO bridge and a controlled instrument-catalogue mapping.
10. Recommended stack for the new application: **React + TypeScript + Vite**, **FastAPI + SQLAlchemy 2 + Alembic + Pydantic**, **PostgreSQL**, **S3-compatible object storage**, and an inbound **WebSocket** endpoint. A Next.js server runtime is not needed for this terminal-style application.
11. The least invasive SSO design is a **new additive SSO bridge route in TradeLens** that reuses the existing `dl_session` login state and issues a signed, short-lived, one-time assertion. The simulator validates it and creates its own session. This requires explicit approval because it adds a route and secret configuration to the production TradeLens application. It does not require changing the existing `users` table or existing login logic.
12. **Cannot be verified from the repository alone:** the actual production Render services, environment variables, Supabase project and live schema, production database contents, DNS/TLS, deployed commit, live Deriv symbol availability and history depth, actual broker contract specifications, data licensing, and production traffic/load. Section 12 lists all unverified items.

---

## 2. Audit method and evidence

The audit used the checked-out repository, its tracked files, project documentation, migrations, and existing tests. No production dashboard, production database, broker account, or live market-data connection was available.

Evidence used:

- Application wiring: `app/main.py`
- Instrument catalogue and market helpers: `app/config.py`
- Authentication: `app/auth.py`
- Database wrapper and SQLite/PostgreSQL behaviour: `app/dbx.py`
- Connect Bearer token (not website SSO): `app/connect.py`, `docs/CONNECT.md`
- Deriv market-data client: `app/deriv.py`, `app/engine/jobs.py`
- Research candle and dataset store: `app/engine/store.py`, `docs/AI_ENGINE.md`
- Tick recorder: `app/engine/sqe_lite.py`, `docs/SQE_LITE.md`
- Existing Academy feature: `app/academy.py`, `docs/ACADEMY.md`
- MT5 account specifications flow: `docs/MT5_ACCOUNTS.md`, `ExportSpecs.mq5`, `DriverlineCompanion.mq5`
- Deployment notes: `driverline/DEPLOY_GUIDE.md`, `driverline/RENDER_SUPABASE_GUIDE.md`
- Migrations and tests directories

The `driverline/` directory contains an older partial copy of the application (for example, `driverline/app/main.py` has fewer modules and routes). It appears to be a legacy snapshot. This was not confirmed with the owner. It should be left untouched and not used as the active source tree without confirmation.

---

## 3. Repository and technology audit

### 3.1 Verified facts

| Area | Finding | Evidence |
|---|---|---|
| Backend framework | Starlette application, Uvicorn server. No FastAPI. | `app/main.py`; `requirements.txt` |
| Frontend | Static HTML, CSS, and vanilla JavaScript served by Starlette. 35 HTML files and 11 JavaScript files were tracked. | `static/`; `app/main.py` static mount |
| Frontend build | No `package.json`, bundler, React, TypeScript, or Next.js configuration found. | Repository file search |
| Charts | No TradingView Lightweight Charts or comparable interactive chart library found. Existing chart use is custom/static or canvas-based. | `static/` search |
| Inbound real-time API | No inbound WebSocket route, CORS middleware, or session middleware found in `app/`. Deriv WebSocket connections are outbound only. | `app/` search |
| Database access | Custom `dbx` wrapper with `?` placeholders translated to `%s` for PostgreSQL. No SQLAlchemy or Alembic. | `app/dbx.py` |
| Schema creation | Modules define `CREATE TABLE IF NOT EXISTS` strings and create tables on first use. | `app/auth.py`, `app/academy.py`, `app/engine/store.py`, and others |
| Migration files | 25 SQL files in `migrations/`. They are manual mirrors/rollback helpers, not run by a migration runner. | `migrations/` |
| Background work | In-process asyncio background tasks registered in `app/main.py` lifespan. | `app/main.py` |
| Tests | 51 `tests/test_*.py` files. Existing tests use temporary SQLite databases and fakes; no live network is required for the inspected tests. | `tests/` |
| CI/CD and infrastructure as code | No `.github` workflows, `render.yaml`, Dockerfile, `package.json`, or equivalent deployment manifest was found. | Repository search |
| Documentation | 37 Markdown documents in `docs/`, plus deployment guides under `driverline/`. | `docs/` |
| Branding | Dark navy background (`#040a1b`), cards `#071533`, cyan/blue accents (`#1aa8ff`, `#4fd8ff`), white text. | `static/theme.css` |

### 3.2 Technology implication

The existing application cannot be reused as the simulator frontend without adding a large new frontend toolchain. A separate React + TypeScript application is the cleaner choice and avoids destabilising the existing static pages. The existing Python market-data and indicator code can be used as **reference material**, but it should not be imported into the independent backend without a deliberate shared-library decision. Copying individual algorithms is safer than coupling deployments.

The existing app's `app/indicators.py` is a good example of reusable logic: SMA/EMA, RSI, MACD, swing points, and structure checks computed over candle lists. It is not a complete simulator indicator suite. ATR, Bollinger Bands, Stochastic, and ADX are not present there. Existing research code has stricter causal tests and MTF indicator conventions that should be reviewed before reuse.

### 3.3 Existing gaps relevant to the simulator

- No order-management or simulated execution engine.
- No pending orders, stop-loss/take-profit lifecycle, partial close, trailing stop, margin, swap, or simulated account ledger for the simulator.
- No position sizing, daily loss, drawdown, exposure, or risk-rule enforcement engine for a simulator.
- No classes, assignments, submissions, assessment rubrics, or grades.
- No scenario-generation engine.
- No controlled simulation clock.
- No manual drawing or annotation persistence.
- No Smart Money Concepts module.
- No instructor/student application roles. Existing roles are service tiers `free`, `member`, and `admin` in `users.tier`.

---

## 4. Existing infrastructure audit

### 4.1 Documented infrastructure

Project documentation describes this production shape:

- **Hosting:** Render web service.
- **Database:** Supabase PostgreSQL, reached with `DATABASE_URL`, normally through a pooler connection string.
- **Public URL:** `https://tradelens360ai.live` (used in documentation, bot links, and tests).
- **Other external services referenced in the repository:** Deriv market-data WebSocket and OAuth, Telegram Bot API, Anthropic API, SMTP, NowPayments, Paystack/other payment references in modules, web push, and a separate MT5 companion EA. These are existing TradeLens concerns and are not needed by the simulator in Phase 1.
- **No S3-compatible object storage integration was found** in the existing application.

### 4.2 Database connection behaviour

`app/dbx.py` uses:

- SQLite at `data/journal.db` when `DATABASE_URL` is absent.
- PostgreSQL through `psycopg` when `DATABASE_URL` is present.
- Tables are created by each module's schema string, and on PostgreSQL the wrapper also runs `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` for tables it creates.
- RLS is enabled with no policies. The application connects as the table owner, so the application is not restricted by those policies. The documented intent is to block Supabase's public REST API, not to isolate application users inside the database.

### 4.3 What this means for the simulator

The simulator should **not** connect to the existing TradeLens/Supabase database. It should have:

- Its own PostgreSQL database or Supabase project.
- Its own runtime database role and migration role.
- Its own `DATABASE_URL` secret, never shared with the browser.
- Its own S3-compatible bucket for large datasets and generated reports.
- Its own service deployment and domain/subdomain.

Using a separate database (or a separate Supabase project) gives clear rollback, independent backups, and no risk to existing tables. Creating a new schema in the existing database is possible but weaker: it shares credentials, connection pools, backup/restore, and blast radius. A separate project is recommended.

### 4.4 Not verified

No production Render or Supabase console was available. The actual deployed service count, region, plan, pooler mode, extension set, database size, backup policy, environment variables, and live schema were not inspected. The repository does not contain infrastructure as code, so the guides cannot be treated as proof of the current production state.

---

## 5. Existing authentication audit

### 5.1 Current TradeLens login

Verified from `app/auth.py`:

- `users` table: integer `id`, unique `email`, `pw_hash`, `tier` (`free`, `member`, `admin`), `blocked`, `created_at`.
- Passwords are hashed with salted `scrypt` (`n=2^14`, `r=8`, `p=1`).
- Signup is invite-code gated. Invite codes live in `invites`.
- Login sets an HTTP-only cookie `dl_session`, `SameSite=Lax`, path `/`, 30-day maximum age, and `Secure` only when `DRIVERLINE_SECURE=1`.
- The cookie contains a compact token: user ID, expiry, a short tag derived from the password hash, and an HMAC-SHA256 signature made with `DRIVERLINE_SECRET` (or a local secret file if unset).
- Every request reads the user from the database and checks `blocked` plus the password tag. A password reset therefore invalidates old cookies.
- Logout only deletes the browser cookie. There is no server-side session/revocation table; an already copied valid cookie remains valid until expiry unless the password changes or the account is blocked.
- Login attempt throttling is held in process memory, so it resets on restart and is not shared between multiple worker processes.
- No CSRF token was found. `SameSite=Lax` is the mitigation in the current code.
- Role checks are server-side (`require_user`, `require_admin`), but roles are service tiers, not instructor/student/simulator roles.

### 5.2 Other identity mechanisms present

These are **not** TradeLens SSO:

- **TradeLens Connect** (`app/connect.py`): a Bearer token with prefix `tlc1`, audience `connect`, 15-minute lifetime, signed with a separate `CONNECT_SECRET`. It is tied to a Telegram link and has a narrow API. It is read-only for many resources. It is not a general website SSO token.
- **Deriv OAuth** (`app/deriv_login.py`, `app/deriv_trade.py`): links a member's Deriv broker account. It is not a login method for TradeLens and must never be reused as the simulator's identity.
- **Telegram initData** (`app/telegram_initdata.py`, `app/connect.py`): verifies Telegram identity for the Mini App. It is not an SSO handoff for the website.

### 5.3 Least-invasive SSO proposal

**Goal:** an already signed-in TradeLens user opens the simulator without a second login. The simulator never receives the TradeLens password, cookie-signing secret, or database credentials.

**Recommended protocol:** an authorization-style redirect using a signed, short-lived, one-time handoff assertion.

Proposed flow (design only; not implemented):

1. The simulator's sign-in screen sends the browser to a new TradeLens route, for example `GET /simulator/sso/start`, with an allow-listed return address. This route does not exist today.
2. TradeLens checks the existing `dl_session` with the existing authentication code. A blocked user is refused. If no valid session exists, the user must sign in through the existing TradeLens login. The exact "return to this page after login" behaviour of the current login page was not verified and must be checked before implementation.
3. TradeLens creates a compact signed assertion (JWT with Ed25519 or RS256) with:
   - issuer: TradeLens
   - audience: the simulator
   - subject: stable TradeLens user ID (not email)
   - key ID (`kid`) for key rotation
   - issued-at and expiry: very short, for example 60 seconds
   - unique one-time ID (`jti`)
   - a nonce/state value
   - an internal credential tag that lets the simulator detect a later password reset or account invalidation
   - no password, plan token, or other sensitive data
4. TradeLens sends the assertion to the simulator callback with an auto-submitting POST form, not a long-lived query parameter. This reduces leakage through logs and referrers.
5. The simulator backend verifies signature, issuer, audience, expiry, key ID, nonce, and allowed callback. It inserts the `jti` into a unique replay-protection record and refuses reuse.
6. The simulator maps the TradeLens subject to a simulator user, checks that the simulator user is active, assigns the simulator role through an explicit mapping/roster, and creates its own opaque server-side session. The browser receives only a first-party simulator session cookie.
7. The simulator session is short-lived and revocable. Logout deletes the simulator session on the server. For account blocking or password reset after sign-in, the simulator should revalidate against TradeLens on a schedule and before sensitive actions, using a back-channel endpoint with service authentication. That endpoint is an optional second TradeLens addition and needs approval.

**Why this design is preferred:**

- No second password and no password sharing.
- No shared database and no shared browser cookie.
- No service-role key in the browser.
- No change to the existing `users` table or existing login logic.
- Short-lived assertion, one-time use, audience restriction, and signature verification limit replay and token misuse.
- Signing keys are separate from `DRIVERLINE_SECRET` and `CONNECT_SECRET`, so compromise of one does not automatically compromise the other.
- A kill switch (`SIMULATOR_SSO=1`) can keep the new TradeLens route disabled until the simulator is ready.

**Proposed additions to the existing TradeLens application (approval required):**

- A new isolated module, for example `app/simulator_sso.py`, with the start route and assertion signing.
- One additional route registration in `app/main.py`.
- New environment variables for the signing key/issuer/audience and the enabled flag.
- Optional: a back-channel status/revalidation route for revocation.
- Optional: a launch link/button in TradeLens pages. The simulator can also link to the TradeLens start route, so a page change is not strictly required.

**No production database migration is required for the signed-assertion design.**

**Role mapping:**

- TradeLens `tier` is **not** an instructor/student role. The simulator must not automatically make every TradeLens `member` an instructor or every `admin` a simulator administrator without a deliberate decision.
- The simulator stores its own roles: `student`, `trader`, `instructor`, `admin`.
- New users get a default role from an approved policy (for example, a pre-provisioned roster or a default independent-trader role). Instructor and admin roles are granted inside the simulator by an administrator.
- Users may hold more than one simulator role if needed; a separate role table is safer than a single role string.

**SSO reporting rule:** the simulator must never state that TradeLens itself provides classroom accreditation or that Deriv endorses the simulator. Any such claim needs separate factual and legal review.

---

## 6. Existing instrument catalogue audit

### 6.1 Source of truth found

The only application catalogue found is `app/config.py`:

- `SYNTHETIC` contains 22 Deriv synthetic indices.
- `REAL_MARKETS` contains 8 forex/gold instruments.
- `INSTRUMENTS = {**SYNTHETIC, **REAL_MARKETS}` gives 30 entries.
- `/api/instruments` returns each key and display name after login.
- `/api/verify` (admin-only) checks each Deriv code against Deriv's live `active_symbols`.
- `market(key)` returns `synthetic`, `forex`, or `metal`.

### 6.2 Full catalogue found

| TradeLens key | Deriv symbol code | Display name | Class |
|---|---|---|---|
| `step` | `stpRNG` | Step Index | synthetic |
| `v10` | `R_10` | Volatility 10 | synthetic |
| `v25` | `R_25` | Volatility 25 | synthetic |
| `v50` | `R_50` | Volatility 50 | synthetic |
| `v75` | `R_75` | Volatility 75 | synthetic |
| `v100` | `R_100` | Volatility 100 | synthetic |
| `v10_1s` | `1HZ10V` | Volatility 10 (1s) | synthetic |
| `v25_1s` | `1HZ25V` | Volatility 25 (1s) | synthetic |
| `v50_1s` | `1HZ50V` | Volatility 50 (1s) | synthetic |
| `v75_1s` | `1HZ75V` | Volatility 75 (1s) | synthetic |
| `v100_1s` | `1HZ100V` | Volatility 100 (1s) | synthetic |
| `boom300` | `BOOM300N` | Boom 300 | synthetic |
| `boom500` | `BOOM500` | Boom 500 | synthetic |
| `boom1000` | `BOOM1000` | Boom 1000 | synthetic |
| `crash300` | `CRASH300N` | Crash 300 | synthetic |
| `crash500` | `CRASH500` | Crash 500 | synthetic |
| `crash1000` | `CRASH1000` | Crash 1000 | synthetic |
| `jump10` | `JD10` | Jump 10 | synthetic |
| `jump25` | `JD25` | Jump 25 | synthetic |
| `jump50` | `JD50` | Jump 50 | synthetic |
| `jump75` | `JD75` | Jump 75 | synthetic |
| `jump100` | `JD100` | Jump 100 | synthetic |
| `eurusd` | `frxEURUSD` | EURUSD | forex |
| `gbpusd` | `frxGBPUSD` | GBPUSD | forex |
| `usdjpy` | `frxUSDJPY` | USDJPY | forex |
| `usdchf` | `frxUSDCHF` | USDCHF | forex |
| `audusd` | `frxAUDUSD` | AUDUSD | forex |
| `usdcad` | `frxUSDCAD` | USDCAD | forex |
| `nzdusd` | `frxNZDUSD` | NZDUSD | forex |
| `xauusd` | `frxXAUUSD` | XAUUSD | metal |

`match_key()` also maps some MT5 broker suffixes to the forex/gold keys using an explicit suffix list. It does not map arbitrary synthetic-index broker names.

### 6.3 Supported timeframes found

- Standard analysed timeframes in `app/config.py`: `D1` (86400 s), `H4` (14400 s), `H1` (3600 s), `M30` (1800 s), `M15` (900 s).
- Research/signal additions: `M5` (300 s), `M1` (60 s).
- Research ingest accepts `M1`, `M5`, `M15`, `M30`, `H1`, `H4`, `D1`, up to 120,000 bars.
- The public candle client uses `CANDLE_COUNT = 300` by default.

### 6.4 Instrument specifications: critical gap

The catalogue contains **identification data, not complete trading specifications**.

Missing from the canonical catalogue:

- Contract size.
- Minimum volume, volume step, maximum volume.
- Tick size and tick value per instrument.
- Margin rate/leverage.
- Swap rates and swap calculation method.
- Commission schedule.
- Trading sessions, holidays, and maintenance closures.
- Quote currency and settlement currency rules.
- Exact price precision.
- Execution constraints such as freeze levels and stop distance limits.

What exists instead:

- `SPREADS` in `app/config.py` is an assumed round-trip cost for the 8 real markets, used for analysis/backtesting, and can be overridden by `DRIVERLINE_SPREADS`. It is **not** a historical bid/ask feed or a broker quote.
- `ExportSpecs.mq5` exports only `symbol,tick_size,tick_value_loss,vol_min,vol_step,vol_max` from a user's MT5 Market Watch.
- `DriverlineCompanion.mq5` reports additional MT5 runtime values including contract size and account free margin.
- `unit_per_lot()` in `app/config.py` contains an important warning: Deriv MT5 has reported synthetic-index tick values that were too small by a factor of 100, so the code takes a conservative maximum of broker tick value and contract size for risk sizing.

**Consequence:** the simulator must not assume standard Forex lot, pip, or tick-value rules. It must use an instrument specification record. In Phase 1, an instrument is tradable only when its specification record has been reviewed and approved. Unverified instruments may remain visible as non-tradable reference instruments or be excluded from practice.

**Live validity not verified:** the Deriv codes were not checked against Deriv's live `active_symbols` during this audit. Production availability can change.

### 6.5 Synchronisation design

The simulator will keep `sim_instruments` with:

- TradeLens catalogue key (`source_key`) and Deriv symbol code.
- Display name and market class.
- Versioned simulation specification.
- Source of each specification and review timestamp.
- Active/tradable flags and reason.

Recommended catalogue flow to avoid a conflicting second market list:

1. Import the 30-entry mapping from a pinned TradeLens catalogue export and record the source commit/checksum.
2. Compare it with a read-only catalogue endpoint or a signed export when available.
3. Fail validation if a TradeLens key is duplicated, renamed, or removed without an approved simulator change.

A read-only internal TradeLens catalogue endpoint would be the cleanest automatic sync, but it is another production change. Without it, a versioned export plus a reconciliation test is the least invasive option. This needs approval.

---

## 7. Existing market-data and reusable logic audit

### 7.1 Deriv market data

- `app/deriv.py` connects server-side to Deriv's public WebSocket and requests `ticks_history` with `style=candles` for the configured timeframes.
- The client returns OHLC candles; it does not return historical bid/ask quotes.
- `app/engine/jobs.py` adds paged candle downloads for research, validates the rows, and registers a SHA-256 dataset hash.
- The existing code explicitly drops a still-forming newest candle during research ingest (`rows[-1]["epoch"] + tf > time.time()`), which is the right general principle for avoiding incomplete bars. The simulator needs the stronger rule: only data at or before the session's simulated timestamp may be visible.

### 7.2 Stored candle data

`app/engine/store.py` defines:

- `market_candles`: symbol, timeframe, epoch, OHLC, optional tick statistics.
- `research_datasets`: symbol, timeframe, first/last epoch, row count, SHA-256, validation status (`valid`, `warn`, `invalid`), report, created time.
- Research runs, trials, model versions, and signals.

This is a useful pattern for immutable dataset versioning, but the simulator must use its own tables and its own validation rules. Reusing the existing research tables would mix simulator data with production research and violate isolation.

### 7.3 Tick data

- `app/engine/sqe_lite.py` records ticks into compressed, checksummed hourly chunks in `sqe_tick_chunks` and a collection log.
- It is off by default (`DRIVERLINE_SQE_LITE=1` enables it).
- Default configured symbol is `R_50`; at most 4 symbols; data cap defaults to 80 MB; initial backfill is 24 hours.
- The tick recorder is research-only and is not a complete historical tick archive.
- `docs/AI_ENGINE.md` states Deriv serves only the last 24 hours of ticks and that longer tick-level views need continuous collection.
- It records Deriv's tick prices, not broker bid/ask quotes or MT5 tick flags.

### 7.4 Historical depth and calendar limitations

Project documentation states that Deriv serves about one year of D1 and H4 history, with probe jobs available to check actual depth. The repository does not prove the live limits for every instrument.

For real markets, the app treats forex and gold as markets that close at weekends and checks whether the newest candle is older than three hours. No complete exchange holiday calendar or per-instrument session calendar was found. The simulator must store and enforce market calendars explicitly rather than infer all closures from candle gaps.

### 7.5 Reuse decision

Use the existing code as reference for:

- Deriv symbol codes and connection patterns.
- Candle pagination and rate-limit handling.
- Dataset checksum and validation ideas.
- Causal indicator tests in the research engine.
- Tick compression ideas if useful.

Do not directly reuse:

- Production database tables.
- Production `dbx` connection/session model.
- Production authentication secrets.
- Research model/status tables.
- Existing signal or AutoTrading tables.

---

## 8. Proposed independent simulator architecture

### 8.1 Overall shape

```text
Browser
  React + TypeScript + Vite
  TradingView Lightweight Charts + custom drawing layer
        |
        | HTTPS REST + secure WebSocket (same-site, first-party session)
        v
Independent Simulator Backend (FastAPI)
  Auth adapter | Users/roles | Market data | Clock | Replay
  Scenario generation | Execution | Positions | Risk
  Accounts | Assignments | Assessment | Reporting | Audit
        |
        +--> Simulator PostgreSQL database
        +--> S3-compatible object storage (large datasets/reports)
        +--> Deriv public market data (for dataset ingestion only)
        |
        +--> Narrow SSO bridge (back-channel/redirect only)
                 |
                 v
        Existing TradeLens application (new additive SSO route)
```

**Deployment recommendation:**

- One independently deployable web service for the simulator in Phase 1 (FastAPI serving both `/api` and the built SPA, or static SPA on a CDN in front of the API).
- One background worker process using the same codebase and database, only if scheduled ingestion/cleanup work needs to be separated from request handling. This is a process split, not a microservice split.
- No Redis or message broker in the first release. Use PostgreSQL for persisted state, unique constraints, leases, and advisory locks. Add a broker later only if measured load requires it.
- One separate PostgreSQL database/project.
- One S3-compatible bucket plus a separate prefix or bucket for reports/exports.
- Recommended hostname pattern: a dedicated subdomain such as `simulator.<trade-lens-domain>`; the exact domain must be approved. The simulator uses its own host-only cookie.

### 8.2 Backend module boundaries

The backend should be a modular monolith with clear package boundaries:

| Module | Responsibility | Prohibited behaviour |
|---|---|---|
| `auth_adapter` | Verify TradeLens SSO assertions, map users, create/revoke simulator sessions | Never store TradeLens passwords or the TradeLens cookie secret |
| `users` / `permissions` | Roles, class membership checks, policy checks | No client-side-only permission checks |
| `market_data` | Instruments, dataset manifests, candle/tick reads, calendars | No future data returned above the session cursor |
| `clock` | Server-authoritative simulation time, pause/resume/rate, locks, events | No arbitrary price generation; no client-authoritative clock |
| `replay` | Deterministic ordered release of market events and bars | No indicator or order access beyond the current cursor |
| `scenarios` | Deterministic generated datasets with seed/version metadata | Never label generated data as historical |
| `execution` | Orders, fills, slippage, commission, swap, SL/TP, pending orders | No instrument-generic pip/lot assumptions |
| `positions` / `accounts` | Position lifecycle, ledger, equity, margin, snapshots | No client-editable balance or P/L |
| `risk` | Rule evaluation, enforcement mode, risk events | Every evaluation must use server-calculated values |
| `assignments` | Classes, assignment versions, rules, deadlines, attempts | Completed assessment evidence is immutable |
| `assessment` | Automated rubric scoring, manual review, feedback | Profitability cannot be sole/dominant default |
| `reporting` | Student/instructor/admin analytics and exports | No cross-user data leakage |
| `audit` | Append-only security and domain event log | No silent edits or deletes |

### 8.3 Frontend recommendation

Use **React + TypeScript + Vite** as a single-page application. This is a compatible alternative to Next.js for a logged-in trading terminal: it has no SEO or server-rendering requirement, keeps the deploy simple, and works with TradingView Lightweight Charts and WebSocket streams.

Recommended frontend areas:

- Login/SSO landing and role-aware shell.
- Market Watch.
- Chart workspace with multiple panes/layouts, drawing tools, indicators, and SMC layers.
- Order ticket and pending-orders panel.
- Positions, history, and account summary.
- Journal and assignment/submission views.
- Instructor class, assignment, clock, monitoring, and grading views.
- Admin dataset/instrument/configuration views.

Brand tokens should copy the existing palette from `static/theme.css`: deep navy background, dark blue cards, cyan/blue accents, white text, green buy, red sell, and amber warning. Reuse the TradeLens logo and existing visual identity only with owner approval and consistent safe-area/responsive handling.

### 8.4 Time-compression engine

The requirement defines the default relationship as **24 real hours = 365 simulated calendar days**. The supplied default factor is `365 / 24 = 15.2083333333`.

To avoid ambiguity, the design should store the rate as **simulated calendar days per real hour**:

- Default: `15.2083333333` simulated days per real hour.
- Equivalent real-time speed: `365` simulated seconds per real second.
- One real minute = `365` simulated minutes = about `6.0833` simulated hours.
- One simulated minute = about `0.16438` real seconds.
- One simulated day = about `3.945` real minutes.

Clock state per session:

- `state`: `running`, `paused`, `finished`, or `terminated`.
- `rate`: rational or high-precision decimal, constrained by instructor/global limits.
- `base_sim_time` and `base_server_time` (with server monotonic anchor for elapsed-time calculation).
- `start_sim_time`, `end_sim_time`, optional real-time deadline, and time-limit settings.
- `control_mode`: student-controlled practice or instructor-controlled assignment/exam.
- `lock_flags`: pause/rate/seek restrictions for examination mode.
- `data_end_time`: when the dataset ends, the clock must automatically stop or be capped. It must not invent prices to keep running.

Clock algorithm:

1. The server is always authoritative.
2. On advance, compute target simulated time from the persisted anchor and the controlled rate.
3. Fetch/release all replay events with event time `<= target`, in deterministic order.
4. Stop at the earliest dataset boundary or configured end.
5. Persist a new anchor and an immutable clock event in one transaction.
6. Send only released state to clients.

Clock events must record: session ID, event type (start, pause, resume, rate change, seek/finish, exam lock/unlock, auto-stop), actor, server wall time, simulated time before and after, old/new rate, reason, and request ID. Clock commands must be idempotent and protected by optimistic concurrency/lease controls so two instructors or reconnects cannot advance the same session twice.

Pause/resume, reconnection, and speed changes must not skip or duplicate historical events. On reconnect, the server computes the current simulated time from the persisted anchor, replays any persisted clock events, and returns a snapshot plus a stream cursor.

Historical timestamp preservation:

- All timestamps are UTC.
- The replay timeline is the actual dataset timeline.
- For continuous instruments, each stored event is released in order at its real historical timestamp.
- For instruments with sessions/closures, the calendar and stored gaps are preserved. A closed market does not receive synthetic candles; the simulation clock may still move through the closure, or the instructor may configure a closure policy for session pacing. The policy must be explicit and recorded.
- The clock may accelerate wall-clock playback; it must not change historical timestamps or create arbitrary future prices.

### 8.5 Historical replay engine

Core rules:

- **Deterministic:** same dataset version, start point, clock rate, seed, and order sequence produce the same fills, P/L, and audit record.
- **Dataset-pinned:** assignments and submissions store the exact dataset ID and checksum. A dataset version is immutable. Replacing a dataset creates a new version; it never edits the old one.
- **Cursor-based visibility:** each session has a server-side `visible_until`/event cursor. REST and WebSocket responses filter on the cursor. A request for a future candle/tick/indicator returns no future data.
- **No look-ahead indicators:** every indicator is calculated only from released, completed candles up to the cursor, unless the UI explicitly shows the currently forming candle from released events. Higher timeframes are aggregated only from completed lower-timeframe bars.
- **Multiple timeframes:** M1 is the canonical base stream where available. M5/M15/M30/H1/H4/D1 are deterministic aggregations or pre-stored datasets with the same cursor semantics.
- **Tick support:** tick replay is supported when a tick dataset exists. OHLC replay is supported with documented conservative intrabar assumptions.
- **Versioning:** dataset manifest includes source, instrument, timeframe, time range, bar/tick count, checksum, validation report, ingestion time, generator version (if generated), and licence/source notes.
- **No silent extrapolation:** at the end of available data, playback stops or pauses. It does not extend the last price.

**Intrabar ambiguity rule for OHLC-only data:**

- If a bar's range touches both stop-loss and take-profit, assume the stop-loss executes first (worst case for the trader).
- For a pending order touched by a bar, fill at the order price or the bar open if the open is already through the price, then apply configured slippage. If the same bar could trigger the pending entry and then hit an adverse stop/target, use the documented conservative order and record that the outcome is ambiguous.
- Any position that cannot be resolved uniquely under these rules must be marked ambiguous for assessment/manual review.
- Examinations that require precise stop/target sequencing must require a tick dataset; the system must refuse or flag an OHLC-only assignment that claims precise sequencing.

### 8.6 Generated scenario engine

Generated scenarios are a separate data source, never merged with historical records.

Minimum scenario record:

- Scenario ID, name, category, generator version.
- Random seed and all generation parameters.
- Instrument and synthetic timeline.
- Output dataset ID/checksum.
- Source label: `generated`.
- Creation author/time and visibility (private practice, class, exam).
- A human-readable disclaimer in the UI: generated market data, not historical records.

Initial categories from the requirement:

- Trending.
- Ranging.
- Volatility expansion.
- Volatility contraction.
- False breakout.
- Reversal.
- Liquidity sweep.
- Consecutive losing period.
- Adverse trading conditions.

Reproducibility: the generator runs server-side from the stored seed/parameters. The complete future path and seed must not be sent to students before release. Even if a student learns the category, the future path must remain server-side.

### 8.7 Execution engine

Execution runs only on the backend. Minimum capabilities:

- Market buy/sell.
- Buy Limit, Sell Limit, Buy Stop, Sell Stop.
- Stop Loss, Take Profit.
- Trailing Stop.
- Partial close.
- Order modification and pending-order cancellation.
- Instrument-specific contract specification.
- Bid/ask execution where the dataset supports it; otherwise a configured spread model clearly labelled as modeled cost.
- Configurable slippage and commission.
- Swap or other charges where the instrument specification defines them.
- Margin checks, free-margin checks, and margin-level rules.
- Position lifecycle from order acceptance through fill, modification, partial close, full close, SL/TP, and expiry/cancellation.

Instrument adapter fields:

- `quote_currency`, `settlement_currency`
- `contract_size`, `tick_size`, `tick_value`
- `volume_min`, `volume_step`, `volume_max`
- `margin_rate` or leverage schedule
- `spread_mode` and spread value
- `commission_schedule`
- `swap_schedule`
- `price_precision`
- `trading_calendar`
- `execution_model` (`tick`, `ohlc_conservative`, or `generated`)
- `spec_source` and `spec_version`

No code may hardcode "one standard lot = 100,000 units" for every instrument. Synthetic indices and other instruments must use their own specification.

### 8.8 Risk-management engine

Server-side rules:

- Fixed lot.
- Fixed monetary risk.
- Percentage of balance risk.
- Percentage of equity risk.
- Maximum risk per trade.
- Daily loss limit.
- Overall drawdown limit.
- Maximum open positions.
- Maximum exposure.
- Minimum risk/reward ratio.
- Mandatory stop-loss.
- Maximum position size.

For each rule, the assignment rule version stores:

- Rule type and parameters.
- Scope.
- Enforcement mode: `block`, `penalise`, `warn_and_record`, `terminate_assignment`.
- Whether the rule is active.
- Any evaluation window or reset policy (for example, simulator day or assignment day).

The server calculates all values from its own ledger and market state. It records each evaluation and breach as an immutable event with the rule version, value at evaluation, threshold, action taken, and affected order/position. `permit but penalise` must create an assessment event even when the order is not blocked. `terminate` must stop the session and lock further trading according to the assignment state machine.

The risk engine must be called before order acceptance and again on modifications, closes, clock advancement, and equity snapshots. It must not trust client-supplied account equity, margin, or P/L.

### 8.9 Account and position model

Use an append-only ledger:

- Orders express intent.
- Deals record fills, partial closes, commissions, swaps, and realized P/L.
- Positions are projections of deal history plus current market price.
- Equity = balance + floating P/L.
- Free margin = equity - used margin.
- Margin level = equity / used margin (with defined behaviour when used margin is zero).
- Daily P/L uses the session's configured day boundary and timezone (UTC by default).
- Drawdown is calculated from the equity high-water mark for the relevant account/session.

Store periodic and event-triggered `sim_account_snapshots` for fast dashboards and for immutable assessment evidence. The ledger remains the source of truth; snapshots are derived and never editable by clients.

### 8.10 Assessment design

Default competence categories from the requirement:

1. Risk management.
2. Market analysis.
3. Position sizing.
4. Strategy execution.
5. Trading discipline.

Design rules:

- Weights are stored in a versioned assessment rubric attached to the assignment.
- Automated scoring uses objective evidence: rule adherence, risk per trade, stop usage, sizing consistency, journal completeness, decision timing, drawdown control, process quality, and outcomes.
- Profitability may be one evidence signal, but it must not be the sole or dominant measure. A safe default is to cap the profitability component at 10–15% and enforce an absolute configured ceiling (for example, no more than 20%) in the assessment engine. The exact default and ceiling need owner approval.
- Manual instructor grading provides a rubric score, comment, and evidence links. Automated and manual scores are shown separately and combined only through the rubric.
- A grade has statuses: draft, auto-complete, manual-pending, final. Once final, the record is immutable. Corrections create a new version or correction record that links to the original and preserves the audit trail.
- Students can see their own results and feedback; instructors see assigned students/classes; admins see aggregate/configuration data as permitted.

---

## 9. Proposed simulator database design

All tables use UUID primary keys where practical, `timestamptz` UTC timestamps, explicit foreign keys, check constraints, and indexes for the access paths below. The names follow the requirement's proposed logical names and can be adapted to project conventions without coupling to the existing TradeLens schema.

### 9.1 Identity and access

| Table | Purpose and key constraints |
|---|---|
| `sim_users` | Simulator identity. `id uuid`, `provider`, `external_subject` (TradeLens user ID, unique per provider), optional email, status, timestamps. No password. |
| `sim_user_roles` | User/role grants. `role` in `student`, `trader`, `instructor`, `admin`; optional scope/class; granted by; unique active grant. |
| `sim_sso_nonces` (support table) | Hashed/opaque assertion `jti` with expiry, consumed time, and unique constraint. Supports one-time assertion replay protection. |

### 9.2 Accounts and configuration

| Table | Purpose and key constraints |
|---|---|
| `sim_accounts` | One simulated trading account per user/session or assignment attempt. Currency, initial balance, status, account mode, lease/version. |
| `sim_account_configs` | Versioned account settings: leverage, margin call/stop-out policy, default commission/spread assumptions, allowed instruments, risk defaults. |

### 9.3 Market data

| Table | Purpose and key constraints |
|---|---|
| `sim_instruments` | Instrument identity and specification version. Unique `(source_key, version)`. Links to TradeLens catalogue key and Deriv code. |
| `sim_datasets` | Immutable dataset manifest: instrument, timeframe, source type (`historical`, `generated`), version, checksum, range, row count, validation state, storage URI, creation metadata. |
| `sim_market_candles` | OHLC bars per dataset. Primary key `(dataset_id, timeframe, open_time)`; check high/low sanity and no duplicate times. Large tables partitioned by dataset/time in PostgreSQL. |
| `sim_market_ticks` | Tick data or chunk index. Tick rows/chunks reference dataset, timestamp, bid/ask/last, sequence. Large tick payloads may be stored in S3 with chunk metadata/checksum in PostgreSQL. |
| `sim_scenarios` | Generated scenario definition: category, generator version, seed, parameters, output dataset ID, visibility, author. `source_type` is always generated. |

Immutability: datasets are insert-only. Database permissions/triggers should reject UPDATE/DELETE on dataset and market-data rows. A new ingestion creates a new dataset version.

### 9.4 Sessions and clock

| Table | Purpose and key constraints |
|---|---|
| `sim_sessions` | Session/assignment attempt: owner, mode, status, dataset pin, clock anchor/rate/state, start/end boundaries, lock flags, control mode, deadline, version. |
| `sim_clock_events` | Append-only clock audit: session, event type, actor, server wall time, sim time before/after, rate before/after, reason, request ID. |

### 9.5 Trading

| Table | Purpose and key constraints |
|---|---|
| `sim_orders` | Order intent/history: account, instrument, side, type, volume, limit/stop price, SL/TP, parent/position link, status, idempotency key, server timestamps. |
| `sim_positions` | Current/historical position projection: account, instrument, side, volumes, entry price, SL/TP, status, opened/closed timestamps. |
| `sim_deals` | Append-only fills and accounting entries: order/position, deal type, volume, price, commission, swap, realized P/L, timestamp, sequence. |
| `sim_account_snapshots` | Derived balance/equity/margin/free margin/margin level/floating P/L/drawdown/daily P/L at a session time or event. |

Use unique constraints for idempotency keys and event sequences so a retried client request cannot double-fill an order.

### 9.6 Classroom and assessment

| Table | Purpose and key constraints |
|---|---|
| `sim_classes` | Class/cohort: name, owner instructor, status, join policy, timestamps. |
| `sim_class_members` | Class membership and class role; unique active membership. |
| `sim_assignments` | Assignment version/template: class, title, instructions, dataset/scenario pin, starting capital, clock settings, time limit, deadline, attempt policy, status. |
| `sim_assignment_rules` | Versioned risk/execution rules and enforcement modes for an assignment. |
| `sim_submissions` | Student attempt/submission: assignment, student, session, state, submitted time, evidence snapshot/hash, attempt number. |
| `sim_assessments` | Rubric and weights: assignment/version, category weights, automated and manual scoring configuration. |
| `sim_grades` | Grade records: submission, rubric version, automated score, manual score, final score, feedback, status, grader, finalized timestamp, correction/supersedes link. Final rows immutable. |
| `sim_trade_journals` | Journal entries linked to session/order/position; tags, notes, screenshots references (object storage), timestamps. |
| `sim_audit_events` | Append-only security/domain audit: actor, action, entity, request ID, before/after safe metadata, hash chain or tamper-evident digest. |

Optional support tables, if required by the implementation: `sim_risk_events` for rule evaluations/breaches and `sim_grade_revisions` for corrections. These keep assessment and risk evidence explicit rather than hiding it in JSON blobs.

### 9.7 Integrity and retention rules

- No cross-database foreign keys to the existing TradeLens database.
- `sim_users.external_subject` is the only identity link; it is not a database FK to another system.
- `sim_sessions.dataset_id` and `sim_assignments.dataset_id` pin immutable dataset versions.
- `sim_submissions` and `sim_grades` preserve the rubric, rule, dataset, and submission evidence hashes used at grading time.
- Completed assessment records are append-only/immutable. Corrections create new records.
- Check constraints should cover volume > 0, price > 0, high >= max(open, close), low <= min(open, close), valid enum states, and non-negative account balances where the business rule requires it.
- Indexes: user/session foreign keys; dataset/time lookups; order/position status; assignment/class membership; grade/submission lookup; audit actor/time.
- Use `timestamptz`; never store local naive timestamps.

---

## 10. Integration boundaries and cross-application changes

### 10.1 Boundary principles

The simulator and TradeLens share **no database, secret, browser session, deployment, or service-role key**. Integration is limited to:

1. SSO identity handoff.
2. User/role mapping in simulator-owned tables.
3. Instrument catalogue mapping.
4. Optional back-channel account-status revalidation.
5. Optional deep links between the two applications.

The simulator must not call TradeLens production trading, subscription, payment, invite-code, token-balance, signal, journal, or analysis endpoints for its core operation. It must not import TradeLens Python modules across deployments.

### 10.2 Changes proposed to existing TradeLens

Every change in this list is **proposed and not implemented**. None is approved yet.

| Change | Reason | Impact | Alternative | Rollback |
|---|---|---|---|---|
| Add `app/simulator_sso.py` and one route registration in `app/main.py` | Let authenticated TradeLens users enter the simulator without a second password | Small, additive; disabled unless `SIMULATOR_SSO=1`; no `users` table change | User copies a signed-in link from TradeLens; still needs a trusted token source or shared secret, which is worse | Remove route/import and unset `SIMULATOR_SSO`; simulator sign-in stops |
| Add signing key and SSO settings to TradeLens environment | Sign short-lived assertions; keep keys out of the repo and browser | Operational secret management only | Use asymmetric keys already managed elsewhere, if one exists (none found) | Remove vars and disable flag; old route returns 404 |
| Optional back-channel status/revalidation route | Detect blocked account or password reset after simulator sign-in | Additive read-only endpoint with service authentication | Short simulator sessions and manual blocking in simulator only; weaker global revocation | Disable endpoint; simulator falls back to short session expiry |
| Optional read-only instrument catalogue endpoint or signed export | Keep the 30-instrument mapping synchronised without a second market list | Read-only endpoint; no trading capability | Pinned export generated from approved TradeLens commit plus reconciliation test | Revert to pinned export; no database impact |
| Optional launch link/button in TradeLens pages | Convenience entry point | Static UI change only | Simulator button links to TradeLens SSO start route | Revert static change |

No change is proposed to:

- `app/auth.py` login/signup/logout logic.
- Existing `users`, `invites`, `usage`, `resets`, subscription, payment, or token tables.
- Existing `dl_session` format or `DRIVERLINE_SECRET`.
- Existing Deriv, Telegram, MT5, signals, auto-trading, copy-trading, or journal logic.
- Existing Render or Supabase infrastructure.

### 10.3 SSO failure behaviour

- If TradeLens is unavailable, existing simulator sessions remain valid until expiry/revalidation policy says otherwise; new SSO sign-ins fail closed with a clear message.
- If the simulator is unavailable, TradeLens remains fully functional.
- A disabled SSO flag does not affect existing TradeLens pages.
- The simulator should allow standalone authorised users only through an explicit simulator configuration (`SIM_STANDALONE_AUTH=1` or equivalent), off by default. Standalone passwords, if ever enabled, live only in the simulator with a separate password-hash design; they must not reuse TradeLens credentials.

---

## 11. Security assessment

### 11.1 Existing TradeLens observations

- Passwords are stored as salted scrypt hashes; no plaintext password storage was found.
- The session cookie is HMAC-signed and HTTP-only. `SameSite=Lax` is set. `Secure` depends on `DRIVERLINE_SECURE=1`; production documentation says to set it.
- There is no server-side session revocation list. Logout deletes the cookie only. Password reset invalidates tokens through the password tag.
- Login throttling is in-memory per process, not durable across restarts or shared workers.
- No CSRF token was found; SameSite is the current mitigation.
- Database RLS is enabled with no policies, but the app connects as table owner. This is a public-API shield, not per-user database isolation.
- Some modules use separate additive tables without foreign keys to `users`; that is an existing design choice and a reason to keep simulator data completely separate.
- The existing app has extensive server-side permission checks for its own resources, but no simulator-grade role model.
- Secrets are documented as environment variables and are not visibly committed in the repository. This does not prove the production environment is clean.

### 11.2 Simulator security controls

**Authentication and session:**

- Only server-side verification of SSO assertions.
- Short-lived signed assertion with exact issuer, audience, expiry, `kid`, and one-time `jti`.
- Allow-list of redirect URIs; state/nonce cookie; reject open redirects.
- Simulator session token: random high-entropy opaque value; store only its hash server-side; HTTP-only, Secure, SameSite=Lax cookie; rotate on sign-in; revoke on logout; idle and absolute timeouts.
- CSRF protection for state-changing cookie-authenticated requests, such as a same-origin custom header + token, even with SameSite.
- No TradeLens cookie is read by the simulator backend and no TradeLens secret is present in the simulator.
- Signing key rotation through `kid`; old public key retained only for the assertion TTL.

**Authorization:**

- Every endpoint checks role and resource ownership on the server.
- Students cannot read other students' sessions, journals, submissions, or grades.
- Instructors can only access assigned classes/students unless an admin grants broader scope.
- Admin actions are audited.
- Assessment evidence is protected from edits after finalization.

**Market-data and clock integrity:**

- Future candles, ticks, indicators, scenario paths, and order outcomes are filtered server-side.
- WebSocket subscriptions are filtered by session cursor; no "send all then hide in UI" approach.
- Session state, clock anchors, account balances, fills, risk decisions, and grades are never accepted from the client.
- Dataset uploads/imports are admin-only, validated, checksummed, and versioned.
- Scenario seeds and full generated paths are server-side secrets for active assignments.

**Application and API:**

- FastAPI/Pydantic input validation; typed enums and bounds.
- Rate limits on sign-in, assertion redemption, orders, and expensive data requests.
- Idempotency keys for order placement, cancellation, and clock commands.
- Strict CORS only if frontend and API are on different origins; preferred deployment is same-origin so no broad CORS is needed.
- WebSocket origin checks and authentication on connect, plus periodic session revalidation.
- Security headers (CSP, HSTS at the proxy, frame-ancestors restrictions, no-store on sensitive responses).
- Structured security logs without passwords, assertion bodies, or secrets.
- Dependency and container scanning in CI once CI exists.
- No Supabase service-role key, database URL, signing private key, or S3 secret in browser code or public build variables.

**Database and storage:**

- Separate runtime and migration database roles; runtime role has only required DML/execute privileges, no DDL.
- RLS as defence-in-depth if exposed through Supabase; do not rely on it instead of backend authorization.
- TLS-required database connections.
- Encrypted backups with tested restore; retention policy defined.
- S3 bucket private by default; object access via short-lived signed URLs only after backend authorization.
- Dataset and audit immutability enforced by permissions/triggers and hash checks.

**Abuse and privacy:**

- Collect minimal identity data. The stable TradeLens user ID is preferred over email; store email only if needed for instructor rosters/notifications.
- Define retention for journals, screenshots, audit events, and grades.
- No real-money trading, no broker credentials, no Deriv tokens in the simulator.
- AI coaching, when added in Phase 4, must be server-side, rate-limited, logged, and clearly labelled as educational assistance, not investment advice.
- Add a visible educational disclaimer and data-use notice before any student pilot.

### 11.3 Residual risks

- A compromised TradeLens signing key could mint simulator identities until the key is rotated. Protect it like a production secret and restrict issuance to the new route.
- A stolen simulator session cookie can act as that user until expiry/revocation. Use short lifetimes, Secure/HTTP-only cookies, CSRF protection, and server-side revocation.
- The existing TradeLens logout is stateless; full immediate cross-application logout requires the optional revalidation design or very short simulator sessions.
- A client can still screenshot or record data it is allowed to see. The system prevents API/stream leakage of unreleased data, not human recording.
- Third-party market-data terms may restrict redistribution or storage. Legal/licence review is a dependency before loading datasets into production.

---

## 12. What cannot be verified from the repository

The following items were **not** verified and must not be assumed:

1. Actual production Render services, regions, instance sizes, build/start commands, or whether the documented guides match production.
2. Actual production environment variables and secret hygiene.
3. Actual Supabase project, database schema drift, table ownership, RLS state, pooler mode, extensions, backups, or data.
4. Which commit is deployed in production.
5. DNS, TLS, custom domain, and whether a simulator subdomain is available.
6. Live Deriv symbol availability for the 30 catalogue entries and actual historical depth per instrument/timeframe.
7. Existence, licensing, and quality of historical tick datasets long enough for compressed-year replay.
8. Actual broker contract specifications for all 30 instruments, including synthetic-index leverage, margin, lot limits, swaps, commissions, and calendars.
9. Existing production traffic, database load, and cost headroom.
10. Whether real users currently rely on the nested `driverline/` tree or any files in it.
11. Exact current behaviour of the login page for returning to an arbitrary `next` URL, which affects the SSO start route.
12. Any real-money, regulatory, tax, privacy, or data-licensing obligations that apply to the operator or academy partners.

Until these are checked, estimates are engineering ranges, not commitments.

---

## 13. Implementation plan, estimates, and approval decisions

### 13.1 Phased plan

#### Phase 1 — Core simulator (after approval)

Deliver:

- Independent repository/folder, frontend shell, FastAPI backend, database and Alembic migrations.
- Independent dev/staging deployment, database, and object storage.
- SSO bridge in development with one-time signed assertions and simulator sessions.
- Instrument catalogue mapping and approved specification records for the pilot instruments.
- Dataset ingestion/validation/versioning; candle replay; conservative OHLC execution; tick replay only where data exists.
- Server-authoritative clock with pause/resume/rate, persistence, reconnect, and audit events.
- Market Watch, chart workspace, basic drawing tools, core indicators, order ticket, pending orders, positions, account summary, risk engine.
- Unit, integration, property-style future-leakage tests, and load tests for the clock/replay path.

Exit criteria:

- Deterministic replay and clock tests pass.
- Future-data protection tests prove that no API/stream exposes data past the cursor.
- Execution, margin, P/L, and risk tests pass across at least the pilot instrument classes, including a synthetic index and a forex/gold instrument.
- Reconnect restores the exact session state.
- SSO works end-to-end in a staging environment without changing TradeLens login logic.
- Security review and rollback path are documented.

#### Phase 2 — Classroom, assignments, and assessment

- Classes, rosters, assignment templates/versions, datasets/scenario pinning, deadlines.
- Instructor clock controls and exam locks.
- Submission workflow, automated rubric, manual grading, feedback, grade immutability.
- Student progress and instructor monitoring.
- Permission and assessment tests.

#### Phase 3 — Advanced indicators, SMC, and scenarios

- Full indicator set and causal calculation tests.
- Manual annotations vs automatically detected structures with clear visual distinction.
- Order blocks, fair value gaps, break of structure, change of character, liquidity zones, equal highs/lows, sweeps, premium/discount.
- Scenario generator and generated-vs-historical labelling.

#### Phase 4 — AI coaching and advanced analytics

- Server-side educational coaching, guardrails, audit, cost controls.
- Analytics for process quality, behaviour patterns, and instructor insights.
- No promise of profitability and no replacement of instructor grading.

#### Phase 5 — Full TradeLens Academy integration, competitions, certification

- Formal integration with approved academy/class structures.
- Competitions and cohort reporting.
- Competency certification workflow with explicit assessment evidence and approval rules.

### 13.2 Estimated effort

Assumption: one experienced senior full-stack/trading-systems engineer, plus part-time QA/UX and owner review. Estimates include design, implementation, automated tests, and documentation for each phase. They exclude data licensing, legal review, stakeholder waiting time, and major scope changes.

| Phase | Person-weeks | Calendar estimate for one engineer |
|---|---:|---:|
| Phase 1 — Core simulator, SSO, replay, execution, risk, terminal | 14–20 | 14–20 weeks |
| Phase 2 — Classroom, assignments, assessment | 7–10 | 7–10 weeks |
| Phase 3 — Advanced indicators, SMC, scenarios | 6–9 | 6–9 weeks |
| Phase 4 — AI coaching and advanced analytics | 5–8 | 5–8 weeks |
| Phase 5 — Academy integration, competitions, certification | 6–10 | 6–10 weeks |
| Cross-cutting QA, security, deployment, documentation | 5–8 | spread across phases |
| **Total** | **43–65 person-weeks** | **roughly 10–15 months for one engineer** |

With two experienced engineers (for example, one frontend and one backend/quant) and part-time QA, the calendar time can reduce, but integration, data work, and review remain dependencies. A Phase 1 pilot with a narrow verified instrument set is the recommended first release; trying to load all 30 instruments and all scenarios at once increases data and validation risk.

### 13.3 Risks and dependencies

| Risk / dependency | Impact | Mitigation |
|---|---|---|
| Historical tick data is short or unavailable | Precise SL/TP sequencing and tick-level exams are limited | Start tick collection immediately after approval; license data if needed; use conservative OHLC rules and flag ambiguous outcomes |
| Missing or wrong instrument specifications | Wrong lot sizing, margin, or P/L | Approve a specification source; keep unverified instruments non-tradable; test synthetic indices separately |
| 365× time compression creates high event rates | Slow terminal, server load, missed events | Pre-aggregate candles, stream by cursor, bound concurrent sessions, load-test 1s instruments, avoid sending every tick to UI if not needed |
| SSO change touches production TradeLens | Login/regression risk | Additive, flag-disabled bridge; no auth logic edits; staging proof; rollback by flag/route removal |
| Existing stateless logout | Simulator session can outlive TradeLens logout | Short simulator sessions; server-side simulator logout; optional revalidation endpoint |
| Shared credentials or database | Cross-product outage or data leak | Separate project/database, separate roles, separate secrets, no service-role key in browser |
| Production drift from repo | Wrong assumptions about schema/deployment | Confirm deployed commit and environment before Phase 1; add IaC/CI for simulator; do not change existing production blindly |
| Grading perceived as profit-only | Educational goal fails | Enforce rubric weights/ceiling; process evidence; instructor review and appeal/correction path |
| Data licensing and educational claims | Legal/commercial exposure | Review data terms, disclaimers, and academy claims before pilot |
| Cost growth from storage and compute | Budget surprise | Start with pilot instruments; tiered storage/S3; measure per-session cost; retention rules |

### 13.4 Decisions requested before Phase 1

Please approve or change these items:

1. **Frontend stack:** React + TypeScript + Vite SPA, using TradingView Lightweight Charts plus custom drawing layers, instead of Next.js.
2. **Backend stack:** FastAPI + SQLAlchemy + Alembic + Pydantic, in an independent backend.
3. **Isolation:** new separate PostgreSQL database/project, new S3-compatible bucket, new backend service, new subdomain, separate secrets. No shared TradeLens database.
4. **SSO approach:** additive TradeLens SSO bridge route using short-lived signed assertions, one-time `jti`, and simulator-owned sessions. Approve the exact production change and key ownership before any deployment.
5. **Revocation policy:** whether to add the optional TradeLens back-channel status endpoint now, or rely first on short simulator sessions and simulator-side revocation.
6. **Catalogue sync:** pinned catalogue export with reconciliation first, or approve a read-only internal TradeLens catalogue endpoint.
7. **Instrument specification source:** who provides and approves the contract specifications for each instrument, especially Deriv synthetic indices.
8. **Pilot instrument set:** the first subset of the 30 instrument mappings with verified specs and data.
9. **Assessment defaults:** default category weights and a hard ceiling for the profitability component. Recommended starting point: profitability at 10% or less, with a configurable maximum of 20%.
10. **Phase 1 authorisation:** approval to begin implementation only after the above are settled.

---

## 14. Phase 0 conclusion

The existing TradeLens application is stable enough to integrate with through a narrow boundary, but it is not a simulator codebase and must not be reshaped into one. Reusing its production database, authentication cookie, or deployment would create unnecessary risk and would violate the isolation requirement.

The recommended path is:

- Build a separate React/TypeScript terminal and FastAPI backend.
- Use a separate PostgreSQL database and S3-compatible storage.
- Implement the authoritative clock, deterministic replay, execution, and risk engines on the server first.
- Integrate only through an approved, additive SSO bridge and a versioned instrument catalogue mapping.
- Treat market data, instrument specifications, and assessment design as explicit approval items, not hidden assumptions.
- Verify the unverified production and data facts before Phase 1 deployment.

**No Phase 1 code has been started. Awaiting review and explicit approval.**

# TradeLens Trading Simulator — Phase 1 Security Review and Rollback

**Status:** Phase 1 code-level review, 17 December 2026. This is an internal design and code review. It is not an independent penetration test or a production accreditation.

## Scope

The simulator is a separate FastAPI + React application in `simulator/`. It has its own database, its own cookie session, and its own deployment files (`simulator/Dockerfile`, `render.yaml`). It does not read the TradeLens session, database, payment, subscription, invite-code, token-balance, or analysis code. The only TradeLens-side change is the optional SSO bridge (`app/simulator_sso.py`) behind `SIMULATOR_SSO=1`.

## Assets and trust boundaries

| Asset | Boundary | Main control |
|---|---|---|
| TradeLens user identity | TradeLens to simulator SSO handoff | Ed25519 signed short-lived assertion, one-time `jti`, state cookie, allow-listed callback |
| Simulator session | Browser to simulator API | Opaque random token stored as SHA-256 hash, HttpOnly cookie, server-side expiry and revocation |
| Session state and orders | Browser to simulator API | Server-authoritative clock, ownership checks on every session, order, and position route |
| Future market data | Server to browser | Cursor-based queries; only bars closed at or before the clock are returned; tests cover API and order triggers |
| Dataset import | Admin browser/CLI to simulator database | Admin role check, CSRF header, all-or-nothing validation, immutable versions, optional SHA-256 check |
| Secrets and database | Host secret store to runtime | Environment variables only; no secrets in the browser build or repository |

## Controls in the Phase 1 code

- **Production fail-closed settings:** `SIM_ENVIRONMENT=production` refuses `SIM_DEV_AUTH=1`. SSO requires a public key. Production SSO requires HTTPS URLs and `SIM_COOKIE_SECURE=1`.
- **CSRF header:** every state-changing route requires `X-Sim-Request: 1`. Cookies are `SameSite=Lax`, `HttpOnly`, and `Secure` when configured.
- **Ownership:** session, candle, clock, order, position, WebSocket, and admin routes check the signed-in user. Roles are checked on the server. Admin dataset upload requires the `admin` role.
- **SSO:** assertions are Ed25519 signed, check issuer, audience, issue time, expiry, and lifetime (maximum 180 seconds). A replayed `jti` is rejected. The bridge is off by default.
- **Data isolation:** the simulator uses its own `SIM_DATABASE_URL`. The sample datasets are labelled `sample`; imported datasets keep the supplied `source_type` and `source_label`. Login and footer show the actual source.
- **Import safety:** CSV import validates headers, timezone-aware timestamps, timeframe alignment, finite positive prices, tick size, OHLC relations, chronological order, duplicates, and closure-calendar gaps before any write. Versions are immutable.
- **Storage:** imported canonical CSV files can be archived to a separate S3-compatible bucket when `SIM_OBJECT_STORAGE_BUCKET` is set. An archive failure rolls back the database import.
- **Execution and risk:** conservative OHLC stop-first rule with an ambiguity flag. Mandatory stop loss, risk per trade, daily loss, drawdown, position count, size, exposure, and risk/reward rules are enforced on the server. Daily swap rollovers are recorded as deals.
- **Headers:** security headers include `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`, and `Cache-Control: no-store` on API responses.

## Verification performed

- Backend tests cover catalogue pinning, import validation, closure calendar, future-bar release guards, clock and replay, execution, risk, SSO verification and redemption, admin import permissions, higher-timeframe aggregation, swap rollovers, and session state reload.
- Frontend production build passes.
- `scripts/load_replay.py` measures replay throughput on a local database. It is a smoke check, not a capacity test for production hardware.
- GitHub Actions workflow `.github/workflows/simulator-ci.yml` runs backend tests and the frontend build for changes under `simulator/`.

## Known limits and open items

- **No independent penetration test.** A third-party review is still recommended before an accredited or public production launch.
- **SSO staging proof is complete.** Staging sign-in, nonce, state mismatch, wrong key, and rollback checks passed on 2026-12-19 (`docs/SIMULATOR_SSO_STAGING_PLAN.md`). Both flags are off after the drill. Production TradeLens SSO still needs owner approval and a production key pair.
- **Tick replay is implemented in code.** A validated, immutable tick file can attach to a non-sample dataset version (`scripts/import_ticks.py`, admin tick import API). Replay uses tick time order for trailing stops, pending orders, stop loss, and take profit; bars without ticks keep the conservative OHLC rule. Ticks are released only after their bar closes and are covered by tests. No verified tick dataset is bundled.
- **No real market data is bundled.** Data licensing, acquisition, and owner review of the pilot trading specifications remain operator tasks. The sample data is generated and clearly labelled.
- **Demo login is a shared trader account.** `SIM_DEV_AUTH=1` is for local and public test instances only. It must stay off in production. Demo login always creates a trader account and cannot grant admin. Admin access needs `scripts/grant_role.py` after sign-in. Do not put real licensed data on a shared test instance.
- **Free Render resources expire.** The test PostgreSQL instance expires 30 days after creation. Use separate production resources and secrets.

## Phase 1 status

See `docs/SIMULATOR_PHASE1_COMPLETION.md` for what is done and what still needs external action
(real data and licensing, production resources and keys, production-sized load check, independent
penetration test).

## Rollback path

1. **SSO bridge:** set `SIMULATOR_SSO=0` on TradeLens. The bridge route returns 404. Set `SIM_SSO_ENABLED=0` on the simulator. Existing simulator sessions expire normally; operators can revoke tokens in `sim_session_tokens`.
2. **Simulator release:** deploy the previous known-good commit. The Phase 1 schema changes are additive; if a rollback needs database rollback, run Alembic downgrade for the specific revision after backing up simulator data.
3. **Test deployment:** delete the `tradelens-simulator-test` web service and `tradelens-simulator-db` database from Render. No TradeLens resource is affected.
4. **Disable sign-in:** set `SIM_DEV_AUTH=0` and `SIM_SSO_ENABLED=0`; the login page shows that no sign-in method is enabled.
5. **Dataset withdrawal:** imported datasets are immutable and session-pinned. Stop new sessions from using a dataset by importing a newer reviewed version; existing sessions keep their original dataset.

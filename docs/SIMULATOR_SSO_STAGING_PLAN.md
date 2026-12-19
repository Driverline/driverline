# TradeLens SSO to Simulator — Staging Plan

**Status:** Verified on staging on 2026-12-19. The full sign-in and the remaining failure checks
passed with the staging test user (`staging-test@tradelens.example`, TradeLens user id 2).
Final state after the rollback drill: both SSO flags are off (`SIMULATOR_SSO=0` on TradeLens staging
and `SIM_SSO_ENABLED=0` on the simulator), and the test user's simulator sessions are revoked.

Key note: the staging simulator already had an `SIM_SSO_PUBLIC_KEY` with no matching private key in
Render. A new staging Ed25519 key pair was generated and both services were updated on 2026-12-19.
The key values remain in Render while both flags are off.

## Goal

Prove that a signed-in TradeLens user can enter the independent simulator on staging with a real Ed25519 key pair, and record exactly what was seen.

## Scope

In scope:

- TradeLens bridge route `/simulator/sso/start` (in `app/simulator_sso.py`, flag `SIMULATOR_SSO`).
- Simulator routes `/api/auth/sso/start` and `/api/auth/sso/callback`.
- Session cookie, user row, role, logout, and rollback.

Out of scope: roles beyond `trader`, back-channel revocation (not built), real market data, and changes to any TradeLens login, database, or payment code.

## Flow under test

1. User opens the staging simulator and clicks **Sign in with TradeLens**.
2. Simulator `/api/auth/sso/start` sets a `sim_sso_state` cookie (path `/api/auth/sso`, HttpOnly, SameSite=Lax, 300 s) and redirects to `SIM_SSO_AUTHORIZE_URL` with `return_to` and `state`.
3. TradeLens bridge checks `SIMULATOR_SSO=1`, the `return_to` allow-list, and the `state` format.
   - If the user is signed out: redirect 302 to `/login.html`. The user signs in and clicks again from the simulator (`login.html` has no next-URL support).
   - If signed in: it returns an auto-submitting POST form with `assertion` and `state`.
4. Browser POSTs the form to simulator `/api/auth/sso/callback`.
5. Simulator checks the `sim_sso_state` cookie, verifies the Ed25519 signature, `iss`, `aud`, `iat`, `exp`, lifetime (max 180 s), and one-time `jti`. It creates or finds the user (`provider=tradelens`, `external_subject=<sub>`, role `trader`, `credential_tag` from `pt`), issues its own session cookie, and redirects 303 to `/`.

## Placeholders

Replace before you start:

- `TL_STAGING` = `https://tradelens-staging.onrender.com`
- `SIM_STAGING` = `https://tradelens-simulator-staging.onrender.com`
- `SIM_DB` = staging simulator PostgreSQL URL (separate database, not TradeLens). The simulator staging
  service uses the separate `tradelens_simulator_staging` database in the Render Postgres instance.

## Step 0 — Record the baseline

Do:

1. Write down the commit SHA deployed on each side.
2. Confirm `SIM_DB` is a separate database from TradeLens.
3. Confirm staging holds no real licensed market data and `SIM_DEV_AUTH=0` on the simulator.
4. Confirm both flags are off: `SIMULATOR_SSO` unset and `SIM_SSO_ENABLED=0`.

Check:

- `curl -s -o /dev/null -w "%{http_code}" $TL_STAGING/simulator/sso/start?return_to=x&state=aaaaaaaa` returns `404`.
- `curl -s $SIM_STAGING/api/config` shows `"sso_enabled": false` and `"dev_auth": false`.

Record: commit SHAs, database names, both status values.

## Step 1 — Create the key pair

Do:

1. Generate one Ed25519 key pair on a trusted machine:

   ```bash
   openssl genpkey -algorithm Ed25519 -out simulator_sso_private.pem
   openssl pkey -in simulator_sso_private.pem -pubout -out simulator_sso_public.pem
   ```

2. Put the private key only in the TradeLens secret store as `SIMULATOR_SSO_PRIVATE_KEY`.
3. Put the public key only in the simulator secret store as `SIM_SSO_PUBLIC_KEY`.
4. Do not commit, print, or paste either key in tickets, chat, or logs.

Check:

- Both keys load without error. Keep the key IDs and fingerprints, not the key text, in the record.

## Step 2 — Deploy the simulator with SSO off

Environment:

```text
SIM_ENVIRONMENT=production          # or the staging value approved by the owner
SIM_DEV_AUTH=0
SIM_AUTO_CREATE_TABLES=0
SIM_AUTO_SEED=0
SIM_COOKIE_SECURE=1
SIM_SSO_ENABLED=0
SIM_DATABASE_URL=<SIM_DB>
```

Check:

- App starts with the settings above.
- `GET $SIM_STAGING/api/config` returns `sso_enabled: false`, `dev_auth: false`.
- `GET $SIM_STAGING/api/auth/sso/start` returns `404`.
- Login page shows only the "no sign-in method" message.
- Separately, a test settings value `SIM_ENVIRONMENT=production` with `SIM_DEV_AUTH=1` fails to start (config guard).

## Step 3 — Deploy the TradeLens bridge with the flag off

Add only these environment variables to the staging TradeLens service. Do not change other TradeLens configuration.

```text
SIMULATOR_SSO=0
SIMULATOR_SSO_RETURN_TO=$SIM_STAGING/api/auth/sso/callback
```

Check:

- `/simulator/sso/start` returns `404`.
- Existing TradeLens sign-in and pages are unchanged.
- No new rows or errors in the TradeLens database or logs.

## Step 4 — Enable SSO on the simulator

Set on the simulator:

```text
SIM_SSO_ENABLED=1
SIM_SSO_PUBLIC_KEY=<public key PEM>
SIM_SSO_AUTHORIZE_URL=$TL_STAGING/simulator/sso/start
SIM_SSO_CALLBACK_URL=$SIM_STAGING/api/auth/sso/callback
SIM_SSO_ISSUER=tradelens
SIM_SSO_AUDIENCE=tradelens-simulator
```

Check:

- App starts. (A missing key, an `http://` URL, or `SIM_COOKIE_SECURE=0` must stop startup in production.)
- `GET $SIM_STAGING/api/config` returns `sso_enabled: true`, `dev_auth: false`.
- Login page shows **Sign in with TradeLens** and no demo button.
- `GET $SIM_STAGING/api/auth/sso/start` returns `302` to `$TL_STAGING/simulator/sso/start?return_to=...&state=...`, with `Set-Cookie: sim_sso_state=...; Path=/api/auth/sso; HttpOnly; SameSite=lax; Secure` and `Cache-Control: no-store`.
- Confirm the browser is redirected to TradeLens and lands on `/login.html` (signed out). No simulator session cookie is issued.

## Step 5 — Enable the TradeLens bridge

Set on TradeLens:

```text
SIMULATOR_SSO=1
SIMULATOR_SSO_RETURN_TO=$SIM_STAGING/api/auth/sso/callback
SIMULATOR_SSO_PRIVATE_KEY=<private key PEM>
SIMULATOR_SSO_ISSUER=tradelens
SIMULATOR_SSO_AUDIENCE=tradelens-simulator
SIMULATOR_SSO_KID=tradelens-simulator-1
```

Check:

- `GET $TL_STAGING/simulator/sso/start?return_to=https://evil.example/cb&state=aaaaaaaaaaaa` returns `400`.
- `GET $TL_STAGING/simulator/sso/start?return_to=$SIM_STAGING/api/auth/sso/callback&state=short` returns `400`.
- Signed out: valid `return_to` and valid `state` returns `302` to `/login.html` with `Cache-Control: no-store`. Nothing else is revealed.
- `GET $TL_STAGING/simulator/sso/start` with valid values but the key removed returns `503` with `{"detail":"Simulator sign-in is temporarily unavailable"}` and no key text in the response body. Restore the key after this check.

## Step 6 — Full sign-in on staging

Do:

1. Clear cookies for both hosts.
2. Sign in to TradeLens staging as a normal test user.
3. Open `$SIM_STAGING`, click **Sign in with TradeLens**, and let the flow finish.

Check the browser network trace:

- `GET $TL_STAGING/simulator/sso/start?...` returns `200` with an HTML form and headers `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`.
- The form contains `assertion` and `state`, and the `action` is exactly `$SIM_STAGING/api/auth/sso/callback`.
- `POST $SIM_STAGING/api/auth/sso/callback` returns `303` to `/` and sets `sim_session` with `HttpOnly`, `SameSite=lax`, `Secure`.
- The browser ends on the simulator chart page, signed in.

Check the simulator database:

- One `sim_users` row with `provider = 'tradelens'`, `external_subject = <TradeLens user id>`, `status = 'active'`.
- Roles for that user are exactly `trader`.
- One `sim_sso_nonces` row for the assertion `jti` with `consumed_at` set.
- One `sim_session_tokens` row, hash only, no raw token.
- `display_name` is set from the email local part of the test TradeLens user, for example `ada` for `ada@example.com`. It has no control characters, no `<`, `>`, `{`, `}` characters, and is at most 80 characters. `email` is empty.
- If the decoded assertion has no usable `name` claim, `display_name` is `TradeLens user`.

Check `GET $SIM_STAGING/api/me` in the browser: `provider: "tradelens"`, `roles: ["trader"]` (or more if you granted them later), `display_name: "<email local part>"`.

Check the page and the decoded assertion:

- The top bar shows the mapped display name.
- The decoded assertion has `sub`, `pt`, and `name` set to the email local part only. It has no `email` claim and no full email address.
- The assertion has no `role` or `roles` claim. If you add one by hand in staging, the simulator still gives only the `trader` role.

Record: timestamp, TradeLens user id, simulator user id, roles, display name, nonce row count, result.

## Step 7 — Repeat sign-in and identity mapping

Do:

1. Sign out of the simulator only, sign in again through SSO.

Check:

- No new `sim_users` row. The same user id is reused.
- A new nonce row exists. The old session is revoked.

Do:

1. Sign out of TradeLens, then open the simulator sign-in link.

Check:

- Redirect to `/login.html`, then retry from the simulator works after sign-in.

## Step 8 — Failure checks on staging

| Test | Action | Expected |
|---|---|---|
| Allow-list | Call TradeLens bridge with a non-listed `return_to` | `400`, no assertion in the body |
| Bad state | Call TradeLens bridge with a short or missing `state` | `400` |
| State mismatch | Post the callback form with a changed `state` or no `sim_sso_state` cookie | `400` "SSO state check failed. Start sign-in again." |
| Callback replay | Resubmit the callback form after success (back button) | `400` state check fails (the state cookie was removed); no new session, no new nonce, user stays signed out in that tab |
| SSO disabled on simulator | Set `SIM_SSO_ENABLED=0`, retry sign-in | Login page hides the button; `/api/auth/sso/start` returns `404`; no user created. Restore after the check |
| Wrong key | Put a different public key on the simulator, retry sign-in | `401` "SSO assertion signature is invalid."; no session; no user created. Restore the correct key after the check |

Notes:

- One-time `jti` replay and expired or too-long assertions cannot be forced reliably in the live flow. They are covered by automated tests (`test_sso.py`, `test_simulator_sso.py`) and must be recorded as **test-verified, not staging-verified**.
- In both failure cases, check that the response does not echo the assertion, the key, or stack traces.

## Step 9 — Authorization checks

Do:

1. As the SSO test user, call `GET $SIM_STAGING/api/admin/datasets`.

Check:

- `403` ("requires the admin role").
- No **Data admin** button in the UI.

Do:

1. Run `grant_role.py --provider tradelens --subject <id> --role admin` against `SIM_DB`, then reload.

Check:

- `GET /api/me` returns `roles` including `admin`. The button appears. No SSO re-login is needed.
- Revoke the role in the database before you continue, if this was only a check.

## Step 10 — Logout and session separation

Do:

1. Click sign out in the simulator, then reload.

Check:

- `POST /api/auth/logout` returns `200`. The session token has `revoked_at` set. `GET /api/me` returns `401`.
- TradeLens is still signed in in its own tab. Signing out of TradeLens does not revoke the simulator session until its expiry (8 h default). Record that as a known limit, not a bug.
- The simulator cookie is not sent to TradeLens and the TradeLens cookie is not sent to the simulator (check cookie domains in the browser).

## Step 11 — Logs and headers

Check:

- TradeLens logs show no key text, assertion text, or `pw_hash`. Only `[simulator_sso] not configured: <ErrorType>` when a key check fails.
- Simulator logs show no assertion or session token.
- `GET $SIM_STAGING/api/config` response has `Cache-Control: no-store` and the standard security headers.

## Step 12 — Rollback drill

Do:

1. Set `SIMULATOR_SSO=0` on TradeLens and `SIM_SSO_ENABLED=0` on the simulator.

Check:

- TradeLens `/simulator/sso/start` returns `404`.
- Simulator login page hides the SSO button. `GET /api/auth/sso/start` returns `404`.
- An already signed-in simulator session still works until it expires. To end all sessions now, set `revoked_at = now` on all unrevoked `sim_session_tokens` rows for the test user and confirm `GET /api/me` returns `401`.
- TradeLens sign-in and other pages still work.

Then decide whether staging stays off or goes back on. Record the final state.

## Verification record

Fill this table in the staging ticket or a new `docs/` note after the run. Do not mark a row verified without the evidence.

Run: 2026-12-19. TradeLens user id 2. Simulator user id `d3164988-aa10-488c-a377-14110108d5be`.
Roles: `trader`. Display name: `staging-test`. Result: pass.

| Item | Result | Evidence |
|---|---|---|
| Commit SHAs on both hosts | verified on staging | Both hosts at `7cd3f21`; final flags-off deploys: TradeLens `dep-dcj08vec6qcc739tbj9g` live, simulator `dep-dcj08vek1f9s739ln8n0` live. |
| Separate simulator database | verified earlier | Simulator staging uses Render Postgres database `tradelens_simulator_staging`; TradeLens staging uses Supabase project `tradelens-staging`. |
| Bridge off by default returns 404 | verified on staging | Before flags on: TradeLens `/simulator/sso/start` returned `404`; simulator `/api/auth/config` showed `sso_enabled: false`. |
| Allow-list and state checks return 400 | verified on staging | Bad `return_to` returned `400` (`return_to is not allowed`); short `state` returned `400` (`state is missing or invalid`). |
| Signed-out user redirects to `/login.html` | verified on staging | Bridge returned `302` to `/login.html` with `Cache-Control: no-store`. |
| Signed-in user completes SSO and lands in the simulator | verified on staging | Bridge returned `200` with form; simulator callback returned `303` to `/`; simulator root returned `200`. |
| Assertion verified with the real staging key | verified on staging | Assertion header `alg=EdDSA`, `kid=tradelens-simulator-1`; simulator accepted the assertion and issued a session. |
| `sim_users` row: provider `tradelens`, subject, active | verified on staging | DB has one row: id `d3164988-aa10-488c-a377-14110108d5be`, provider `tradelens`, external_subject `2`, status `active`, display_name `staging-test`, email NULL, credential_tag `ab042ad389`. |
| Role is `trader` only | verified on staging | `GET /api/me` returned `roles: [\"trader\"]`. |
| Display name mapped from email local part, sanitized, full email absent | verified on staging | Assertion `name` is `staging-test`, no `email` claim; `GET /api/me` returned `display_name: staging-test`. |
| Nonce row consumed | verified on staging | DB row for jti `R8M2lJXqX4oa2LWEmwGDBmsr`: `consumed_at` set to `2026-12-19T04:07:49.707646+00:00`; `expires_at` matched the assertion `exp`. |
| Session cookie: HttpOnly, SameSite=Lax, Secure | verified on staging | Callback `Set-Cookie` had `HttpOnly`, `Secure` and `SameSite=lax`. |
| Repeat sign-in reuses the same user | verified on staging | After logout (`/api/me` returned `401`), a fresh SSO sign-in returned the same simulator user id. |
| State mismatch rejected with 400 | verified on staging | Altered `state` with the correct `sim_sso_state` cookie returned `400` (`SSO state check failed. Start sign-in again.`). No session cookie was set and no nonce row was created. |
| Wrong key rejected with 401 | verified on staging | Temporary different public key on the simulator made the callback return `401` (`SSO assertion signature is invalid.`). No session cookie, no nonce row, no new session token, and no user change. Original public key was restored and sign-in worked again. |
| SSO-enabled user has no admin access | verified on staging | `GET /api/admin/datasets` returned `403` (`This action requires the admin role.`). |
| Logout revokes the simulator session | verified on staging | `POST /api/auth/logout` returned `200`; `GET /api/me` then returned `401`. |
| Rollback to flags off works | verified on staging | Set both flags to `0`. TradeLens bridge returned `404`; simulator `/api/auth/config` showed `sso_enabled: false`; simulator `/api/auth/sso/start` returned `404`. Existing simulator session still returned `200` before revoke. Revoked 3 unrevoked test-user tokens (`revoked_at=now`), then `/api/me` returned `401`. TradeLens `/login.html` and login returned `200`. Final state: flags off. |
| No changes to TradeLens login or database | verified for login; database not rechecked | Normal test user login returned `200`; no TradeLens data was changed and DB rows were not rechecked. |

## Verified vs unverified

Record as **verified on staging** only what you directly saw in the run above: the facts in the table with evidence.

Record as **test-verified only**:

- One-time `jti` replay rejection (`test_sso.py::test_redeem_creates_simulator_user_and_rejects_replay`).
- Expired, tampered, wrong-audience, and over-long assertions (`test_sso.py`).
- Missing key returns 503 without key text (`test_simulator_sso.py`).
- Display name claim sanitization and no full email in the assertion (`test_simulator_sso.py`).
- Display name cleaning, length limit, fallback, and trader-only roles with a forged role claim (`test_sso.py`).
- Settings guards (`test_config.py`).

Record as **unverified** until done:

- Any host not in this run (production, other staging).
- Cross-user isolation with two real TradeLens users.
- Behaviour when a TradeLens account is deleted or its password changes. No back-channel revocation exists; only the `pt` credential tag is stored.
- Email for SSO users (the simulator stores no email for SSO users).
- Display name changes on TradeLens. The simulator updates the name at the next SSO sign-in only.
- Independent penetration test of the SSO path.
- Key rotation (the `kid` header is sent but the simulator has one configured key, so rotation needs a scheduled maintenance step and a new public key).
- Timing behaviour under clock skew between hosts.

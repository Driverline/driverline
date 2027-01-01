# Enable TradeLens SSO on the Render staging simulator — exact steps

Use this after you have:

- a deployed TradeLens staging site on Render (called `TL_STAGING` below). It exists now:
  `https://tradelens-staging.onrender.com`. See `docs/TRADELENS_STAGING_RENDER_PLAN.md` for its setup,
- a normal test user on that site,
- one Ed25519 key pair.

Do not add a placeholder key. Do not set `SIM_SSO_ENABLED=1` before the real public key is saved.

Fixed values:

| Name | Value |
|---|---|
| Simulator staging service | `tradelens-simulator-staging` (`srv-dci9ivl9el5s73atcop0`) |
| `SIM_STAGING` | `https://tradelens-simulator-staging.onrender.com` |
| Simulator callback URL | `https://tradelens-simulator-staging.onrender.com/api/auth/sso/callback` |
| `TL_STAGING` | `https://tradelens-staging.onrender.com` (no trailing slash) |
| TradeLens bridge URL | `https://tradelens-staging.onrender.com/simulator/sso/start` |

The simulator staging service already has `SIM_ENVIRONMENT=production`, `SIM_DEV_AUTH=0`,
`SIM_AUTO_CREATE_TABLES=0`, `SIM_AUTO_SEED=0`, `SIM_COOKIE_SECURE=1`, `SIM_SSO_ENABLED=0`,
and `SIM_DATABASE_URL` pointing at the separate staging database. Do not change these.

## 1. Make the key pair (on your own machine)

Run in a folder that is not inside any git repository.

On a computer:

```bash
mkdir -p ~/sso-keys && cd ~/sso-keys
openssl genpkey -algorithm Ed25519 -out simulator_sso_private.pem
openssl pkey -in simulator_sso_private.pem -pubout -out simulator_sso_public.pem
chmod 600 simulator_sso_private.pem simulator_sso_public.pem
```

On Android with Termux:

```bash
pkg install openssl-tool
mkdir -p ~/sso-keys && cd ~/sso-keys
openssl genpkey -algorithm Ed25519 -out simulator_sso_private.pem
openssl pkey -in simulator_sso_private.pem -pubout -out simulator_sso_public.pem
chmod 600 simulator_sso_private.pem simulator_sso_public.pem
```

The `openssl` package in Termux does not include the command. If you see
`The program openssl is not installed`, install `openssl-tool` as shown above.

Check the files:

```bash
head -1 simulator_sso_private.pem
head -1 simulator_sso_public.pem
```

Expected: `-----BEGIN PRIVATE KEY-----` and `-----BEGIN PUBLIC KEY-----`.

- Keep `simulator_sso_private.pem` only for step 5.
- Never commit, paste in chat, or paste in a ticket.
- Do not change or reformat the key files.
- To copy a key on the phone, run `cat simulator_sso_public.pem` or
  `cat simulator_sso_private.pem` and copy all lines from `BEGIN` to `END`, with the real line breaks.

## 2. Simulator staging: add the public key while SSO is still off

1. Open Render Dashboard → **tradelens-simulator-staging** → **Environment**.
2. Click **Add Environment Variable**.
3. Key: `SIM_SSO_PUBLIC_KEY`
4. Value: paste the full text of `simulator_sso_public.pem`, including the
   `-----BEGIN PUBLIC KEY-----` and `-----END PUBLIC KEY-----` lines, with the real line breaks.
   Do not use `\n` here. The simulator does not convert `\n` in the public key.
5. Click **Save Changes**. Render restarts the service.

Check:

```bash
curl -s https://tradelens-simulator-staging.onrender.com/api/auth/config
```

Expected: `"sso_enabled": false` and `"dev_auth": false`. The key alone does not turn SSO on.

## 3. Simulator staging: turn SSO on

Still in **tradelens-simulator-staging** → **Environment**, add these five values. You can add them
one by one, or use **Add Environment Variable** for each:

| Key | Value |
|---|---|
| `SIM_SSO_ENABLED` | `1` |
| `SIM_SSO_AUTHORIZE_URL` | `https://tradelens-staging.onrender.com/simulator/sso/start` |
| `SIM_SSO_CALLBACK_URL` | `https://tradelens-simulator-staging.onrender.com/api/auth/sso/callback` |
| `SIM_SSO_ISSUER` | `tradelens` |
| `SIM_SSO_AUDIENCE` | `tradelens-simulator` |

Click **Save Changes**. The service restarts.

If the deploy fails to start, open **Logs**. A startup error names the bad setting. Common causes:

- `SIM_SSO_AUTHORIZE_URL` or `SIM_SSO_CALLBACK_URL` does not start with `https://`.
- `SIM_SSO_PUBLIC_KEY` is empty or is not pasted as a PEM key.
- `SIM_COOKIE_SECURE` is not `1`.

Check:

```bash
curl -s https://tradelens-simulator-staging.onrender.com/api/auth/config
curl -s -D - -o /dev/null https://tradelens-simulator-staging.onrender.com/api/auth/sso/start
```

Expected:

- Config shows `"sso_enabled": true` and `"dev_auth": false`.
- `/api/auth/sso/start` returns `302` to
  `https://tradelens-staging.onrender.com/simulator/sso/start?return_to=...&state=...`.
- The response has `Set-Cookie: sim_sso_state=...; Path=/api/auth/sso; HttpOnly; SameSite=lax; Secure`
  and `Cache-Control: no-store`.

At this point the simulator login page shows **Sign in with TradeLens**. A click goes to the
TradeLens staging URL and returns `404` until step 4 is done.

## 4. TradeLens staging: add the bridge settings with the flag off

Do this only on the **TradeLens staging** Render service `tradelens-staging`. Do not edit the live
TradeLens service `driverline`.

1. Open Render Dashboard → `tradelens-staging` → **Environment**.
2. Add these values:

| Key | Value |
|---|---|
| `SIMULATOR_SSO` | `0` |
| `SIMULATOR_SSO_RETURN_TO` | `https://tradelens-simulator-staging.onrender.com/api/auth/sso/callback` |
| `SIMULATOR_SSO_PRIVATE_KEY` | full text of `simulator_sso_private.pem` (real line breaks, or a single line with `\n` between lines; the bridge accepts both) |
| `SIMULATOR_SSO_ISSUER` | `tradelens` |
| `SIMULATOR_SSO_AUDIENCE` | `tradelens-simulator` |
| `SIMULATOR_SSO_KID` | `tradelens-simulator-1` |

3. Click **Save Changes**. Render restarts the staging TradeLens service.

Check:

- `https://tradelens-staging.onrender.com/simulator/sso/start` returns `404`.
- Existing TradeLens staging sign-in and pages still work.

## 5. TradeLens staging: turn the bridge on

1. In the same **Environment** page, change `SIMULATOR_SSO` from `0` to `1`.
2. Click **Save Changes**. Render restarts the service.

Check:

```bash
# Bad callback: must return 400
curl -s -o /dev/null -w "%{http_code}\n" \
  "https://tradelens-staging.onrender.com/simulator/sso/start?return_to=https://evil.example/cb&state=aaaaaaaaaaaa"

# Short state: must return 400
curl -s -o /dev/null -w "%{http_code}\n" \
  "https://tradelens-staging.onrender.com/simulator/sso/start?return_to=https://tradelens-simulator-staging.onrender.com/api/auth/sso/callback&state=short"

# Valid values while signed out: must return 302 to /login.html
curl -s -o /dev/null -w "%{http_code} %{redirect_url}\n" \
  "https://tradelens-staging.onrender.com/simulator/sso/start?return_to=https://tradelens-simulator-staging.onrender.com/api/auth/sso/callback&state=aaaaaaaaaaaa"
```

Expected: `400`, `400`, `302 https://tradelens-staging.onrender.com/login.html`.

## 6. Test the full sign-in

1. Clear cookies for both hosts.
2. Sign in to TradeLens staging as a normal test user.
3. Open `https://tradelens-simulator-staging.onrender.com`.
4. Click **Sign in with TradeLens**.
5. The browser must end on the simulator chart page, signed in.

Then run the checks and fill the record table in `docs/SIMULATOR_SSO_STAGING_PLAN.md`, steps 6 to 12.
Step 6 covers the user row, role, display name, nonce, and session cookie. Step 9 covers the admin
denial check. Step 12 covers rollback.

## 7. Rollback (at any time)

Render Dashboard → each service → **Environment** → set:

- Simulator staging: `SIM_SSO_ENABLED=0` → **Save Changes**.
- TradeLens staging: `SIMULATOR_SSO=0` → **Save Changes**.

Expected:

- Simulator login page hides **Sign in with TradeLens**.
- Simulator `/api/auth/sso/start` returns `404`.
- TradeLens `/simulator/sso/start` returns `404`.
- Existing simulator sessions keep working until they expire, or until you set `revoked_at` on the
  `sim_session_tokens` rows.

You can leave the key values in place while the flags are `0`. Remove them only if you no longer
need them. If you rotate keys later, replace the private and public keys on both sides while both
flags are `0`, then turn the flags back on.

## Notes

- If TradeLens staging is not hosted on Render, use the same six variable names in that host's
  secret store. The values and order stay the same.
- Render environment values are visible to anyone who can open the service settings. Do not add
  extra team members for this test.
- The key pair is for staging only. Use a new key pair for production.

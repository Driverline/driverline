# TradeLens staging on Render — short plan

**Goal:** create a separate TradeLens staging web service on Render for the simulator SSO test.
Do not change the live TradeLens service `driverline` or its data.

**Status:** created and live. Invite code and normal test user are ready. The SSO bridge and
simulator SSO passed the full staging sign-in and failure checks on 2026-12-19. After the rollback
drill both flags are off (`SIMULATOR_SSO=0`, `SIM_SSO_ENABLED=0`), and the test user's simulator
sessions are revoked. The staging admin password was deleted after the admin sign-in.

Created values:

- Supabase project: `tradelens-staging`, ref `llvhoieouhkknxvecdvn`, region `eu-central-1`, plan free.
- Render web service: `tradelens-staging`, id `srv-dcivel6gekts7388i69g`,
  URL `https://tradelens-staging.onrender.com`.
- Live deploy: `dep-dcivet360jas738cotq0` at commit `7cd3f21`.
- `DRIVERLINE_ADMIN_PASSWORD` is deleted from Render after the admin sign-in.
- Checked after deploy: staging `/login.html` returns `200`; staging `/simulator/sso/start`
  returns `404`; live `https://driverline.onrender.com/login.html` returns `200`.
- Staging database has 27 public tables, row-level security on all 27, one admin user
  (`tradelens.360ai@gmail.com`), one invite code (`STAGING-SSO`, 0 uses left), and one normal
  test user (`staging-test@tradelens.example`, id 2, tier free).

## Rules

- Use the same GitHub repo (`Driverline/driverline`), but a new Render service with a new name,
  new URL, new secret, and new database.
- Do not copy `DATABASE_URL`, `DRIVERLINE_SECRET`, admin passwords, `ANTHROPIC_API_KEY`,
  payment keys, Telegram keys, push keys, or SMTP keys from `driverline`.
- Do not point staging at the live database or Supabase project.
- Do not edit any setting on the `driverline` service.
- Keep `SIMULATOR_SSO=0` at first. Add the private key later, as in
  `docs/SIMULATOR_RENDER_SSO_STEPS.md`.

## 1. Database

Render allows one free Postgres per workspace, and the simulator already uses it. Use one of these:

- a new free Supabase project for staging (recommended), or
- a paid Render Postgres instance for staging.

Save the staging connection string. Use the Supabase pooler URL (IPv4), not the direct URL.
This is the staging `DATABASE_URL`.

## 2. Render web service

In the Render Dashboard, create a new **Web Service** from `Driverline/driverline`:

| Setting | Value |
|---|---|
| Name | `tradelens-staging` |
| Region | Frankfurt (same as the simulator staging) |
| Branch | `main` |
| Root directory | empty (repo root) |
| Runtime | Python |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'` |
| Health check path | `/login.html` |
| Instance type | Free |
| Auto-deploy | No (deploy by hand during the test) |

The URL will be `https://tradelens-staging.onrender.com` (or the exact URL Render shows).
Write it down as `TL_STAGING`.

## 3. Environment variables (staging service only)

Add these before the first deploy:

| Key | Value |
|---|---|
| `DATABASE_URL` | the staging database connection string from step 1 |
| `DRIVERLINE_SECRET` | a new random string from `python3 -c "import secrets;print(secrets.token_hex(32))"` |
| `DRIVERLINE_SECURE` | `1` |
| `DRIVERLINE_BASE_URL` | `https://tradelens-staging.onrender.com` (use the exact URL) |
| `DRIVERLINE_ADMIN_EMAIL` | a staging admin email you control |
| `DRIVERLINE_ADMIN_PASSWORD` | a strong staging password (8+ characters). Delete this variable after the first login |
| `SIMULATOR_SSO` | `0` |
| `SIMULATOR_SSO_RETURN_TO` | `https://tradelens-simulator-staging.onrender.com/api/auth/sso/callback` |

Leave `ANTHROPIC_API_KEY`, `SMTP_*`, payment keys, Telegram keys, and push keys unset.
Features that need them stay off, and no staging email is sent.

Do not add `SIMULATOR_SSO_PRIVATE_KEY` yet.

## 4. Deploy and check

1. Deploy the service. The first load may be slow on the free plan.
2. Check:
   - `https://tradelens-staging.onrender.com/login.html` returns `200`.
   - `https://tradelens-staging.onrender.com/simulator/sso/start` returns `404`.
   - The live `https://driverline.onrender.com/login.html` still returns `200`.
3. Sign in to staging with the staging admin email and password. Delete the
   `DRIVERLINE_ADMIN_PASSWORD` variable after this login.
4. Done: invite code `STAGING-SSO` (1 use) created, and normal test user
   `staging-test@tradelens.example` (id 2, tier free) created with it. Do not reuse a live
   TradeLens account.
5. Confirm the staging database has its own rows in its own Supabase project or Render
   database. The live database must show no new rows from this test.

## 5. Next step

Done: the SSO bridge settings and a staging Ed25519 key pair are set on both services. The
full sign-in and failure checks passed. After the rollback drill both SSO flags are off. See
`docs/SIMULATOR_SSO_STAGING_PLAN.md` for the run record.

## Rollback and cleanup

- To pause the test: set `SIMULATOR_SSO=0` on `tradelens-staging` and `SIM_SSO_ENABLED=0`
  on `tradelens-simulator-staging`.
- To remove staging: delete the `tradelens-staging` Render service and the staging database
  or Supabase project. Remove the staging keys and admin variables first.
- Check that the `driverline` service, its database, and its users did not change.

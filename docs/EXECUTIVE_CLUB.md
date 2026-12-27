# TradeLens Executive Club

An invitation-only membership programme inside TradeLens. It is additive: every table is new (`ec_*`) and no
existing signal credit, wallet balance, token price or subscription entitlement changes.

## Modules

| File | Role |
| --- | --- |
| `app/execclub.py` | Tiers, equity policy, members, invitations, referrals, agreements/acceptances, audit log, membership + invitation admin API |
| `app/execclub_billing.py` | Registration fee, 15% quarterly AI fee, profit-share ledger, high-water mark, statements, settlement, billing option, billing admin API |
| `app/execclub_mt5.py` | Live USD account linking, EA report equity snapshots, closed-deal import, AI trading gate, MT5 admin API |
| `app/execclub_events.py` | Events, business opportunities and right-of-first-refusal (ROFR) offers |
| `migrations/2026_12_executive_club.sql` | Idempotent Postgres mirror of the `ec_*` schema |
| `DriverlineCompanion.mq5` | Closed deals now also report `commission` (including broker fee) and `swap`; `profit` is gross |

## Tiers (non-overlapping, enforced on the server)

| Tier | Registration fee | Approved equity | Member / TradeLens share |
| --- | --- | --- | --- |
| Executive | $500 (one time, 1 year cover) | $10,000 to under $50,000 | 50 / 50 |
| Elite | $1,000 | $50,000 to under $150,000 | 60 / 40 |
| Sovereign | $1,500 | $150,000 to $500,000 | 70 / 30 |

## Invitations

* For existing TradeLens accounts only (`email` must match an account).
* Admin founding invitations, or an active member referral (the referral carries the member's tier; max 5 open).
* One code, issuer, tier, expiry; states `pending`, `used`, `expired`, `revoked`; no reuse.
* Redeeming creates an application (`applied`). An administrator approves (tier + approved equity, bounded by the
  tier range) or rejects. The admin has final authority. Rejected accounts can be invited again.
* TradeLens signup invite codes (`auth.py` `invites`) are never accepted here.

## Fees and billing

* **Registration fee** — fixed `ec_reg_<tier>` product in `credits.EC_CATALOG`. Paid through any ordinary billing
  channel (manual USDT, NOWPayments, Naira) or recorded offline by an admin with a reference. One per member
  (unique index). Sets membership `active` and `fee_expires_at = now + 365 days`.
* **Option A, quarterly AI fee** — product `ec_qfee`, priced on the server at 15% of the approved equity at the
  start of the calendar quarter (approved equity in force then; a member who joined inside the quarter uses their
  first approved equity). Paid upfront; covers `[quarter start, next quarter start)`. When it ends the service
  period becomes `expired`; membership status and MT5 links are untouched. AI trading pauses until the next fee.
* **Option B, profit sharing** — closed deals are imported once per MT5 deal into `ec_ps_ledger` with profit,
  commission and swap; net = profit + commission + swap. Only deals closed at or after the account started
  profit-share billing count. Each calendar quarter is a statement (`ec_ps_periods`): eligible profit is total
  realized net above the high-water mark, so earlier losses are recovered first. The TradeLens share is taken only
  from eligible profit. An admin closes due periods, records the settlement reference, and may record adjustments
  or withdrawals (a withdrawal lowers the high-water mark to the remaining realized total).
* **Exclusive** — Option A and Option B are mutually exclusive per member. A member accepts the terms of only one
  option (`fee_billing` or `profit_share`). Accepting one option's terms, or choosing it on a linked account, locks the
  membership to that option: the other option's terms cannot be accepted, the other option cannot be chosen on any
  account, and the quarterly fee cannot be paid or granted. Unlinking and linking the account again does not unlock
  the other option. Agreement version `2026-12-v2` states this rule.
* EC products never appear in the ordinary shop list, are excluded from referral rewards, and are refused by the
  wallet payment endpoint. No signal credits or wallet money are used for any EC fee.

## MT5 and the AI trading gate

* Reuses `mt5_requests.py` and `ea.py`. Only **live USD** accounts can be linked (checked from the EA's report).
* `credits.mt5_can_report` gains an Executive Club exception while the membership is `approved` or `active`, so
  the EA can report the account before and after linking.
* `execclub_mt5.ai_trading_allowed(user, con, ea_account_id)` is the gate used by `autotrade.allowed()`:
  active membership (registration fee current), linked live USD account, chosen billing option, active fee period
  or open profit-share period, live equity not above the tier maximum. A new profit-share period is refused while
  observed equity is above the approved operating equity, and while an earlier statement is unsettled.
* `ea.report` calls `execclub_mt5.on_report` (equity snapshot, live/USD check) and `execclub_mt5.on_closed`
  (profit-share import). `journal.import_mt5` computes net P&L the same way (gross + commission + swap), so the
  journal is unchanged for older EAs and now includes costs for new ones.

## Feature flag and rollout

* `ec_settings.mode` = `off` (default) | `admin` | `pilot` | `public`.
  * `off`: all member APIs refuse; admin APIs still work for setup.
  * `admin`: admin only.
  * `pilot`: admin, ordinary `member` tier accounts, accounts with a membership record, and invited accounts.
  * `public`: everyone signed in sees the landing/member API (redeeming still needs a valid invitation).
* Rollout order: run `migrations/2026_12_executive_club.sql` (or let the app create the tables) → deploy with mode
  `off` → test with mode `admin` → `pilot` with founding invitations → `public`.
* Set `DRIVERLINE_BASE_URL` so invitation links are correct.

## Rollback

* Set `ec_settings.mode` to `off` (Admin API `POST /api/admin/execclub/mode`). This closes every member path at
  once; existing TradeLens features are unaffected because no existing table was changed. Drop the `ec_*` tables
  (see the rollback comment in the migration) only while no paid member or open ledger exists.
* The Companion EA update is backward compatible: older EAs omit `commission`/`swap`, which are read as 0.

## Member pages (Phase 3)

* `static/executive.html` — membership overview, invitation code redemption, agreements UI (read and accept each
  version), tier table, referrals, events/opportunities and ROFR offers. The Overview link opens it from the
  Executive Club tab and Home tile, which appear only when `/api/execclub` allows the account.
* `static/executive-billing.html` — registration fee and quarterly AI fee payment through the existing billing
  endpoints (manual USDT, Naira bank transfer, automatic USDT), Option A/B choice per linked account, fee periods,
  profit-share statements with ledger detail, and payment history. Naira and automatic crypto finish on
  `billing.html`, which already shows those payment instructions.
* `static/executive-mt5.html` — account linking flow. Connect MT5 on `mt5.html` with the existing request flow, then
  link a live USD account here; list, gate reason and unlink linked accounts. Member endpoints:
  `POST /api/execclub/accounts/link`, `POST /api/execclub/accounts/{aid}/unlink`.
* Styles reuse `theme.css`; `auth.js` adds the Executive Club tab and `index.html` adds its icon and Home tile.

## Admin pages (Phase 4)

* `static/admin-executive.html` — one admin page with section tabs: **Mode** (overview counts, tier table, feature
  flag), **Invitations** (create, copy link, revoke), **Members** (approve with tier and equity, reject, record the
  offline registration fee, adjust equity, suspend/reactivate/end), **Billing** (close due periods, close or settle
  profit-share statements, record withdrawals/adjustments, quarterly fee periods), **Accounts** (link an eligible
  live USD MT5 connection on behalf of a member, unlink, inspect status), **Events & offers** (create events or
  opportunities, publish/close, decide applications, create and list ROFR offers).
* It uses the Phase 2 admin APIs. `GET /api/admin/execclub/accounts` also returns `available`: the MT5 connections
  of approved or active members with the live/USD check, so an administrator can pick one to link.
* Entry points: Admin card in `admin.html`, the **Executive** tab in `auth.js` and a tile in `index.html`.

## Known limits

* There is no dedicated brand artwork yet; pages use the existing app logo and theme.
* Automatic crypto/Naira EC fee orders still require the ordinary billing switch to be open for public payments
  (manual USDT order creation has an EC exception). Profit-share settlement is recorded by an admin with a
  reference; it does not create a payment-provider invoice yet.
* Statement closing is triggered by the admin endpoint `POST /api/admin/execclub/billing/close_due`; there is no
  automatic loop yet. Schedules are calendar quarters in UTC.
* Equity snapshots are stored when the reported value changes; there is no historical equity chart API yet.
* PostgreSQL check (2026-12-26): `migrations/2026_12_executive_club.sql` applied twice on PostgreSQL 16, all 17
  `ec_*` tables created with row-level security on; the Executive Club test suites pass on PostgreSQL, both when
  the app creates the tables and when the migration runs first. Production database not changed by this check.

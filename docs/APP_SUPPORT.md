# In-app customer support (Support page for signed-in members)

Status: **code ready and tested on SQLite; no new environment variables and no migration needed to start.**

A signed-in member opens **Support** (`/support.html`) in the TradeLens web app (the Android app is the same web app) and
writes to support there. No Telegram account is needed and the member stays in the app. Messages land in the same
**Admin > Telegram** inbox (`/admin-telegram.html`) as the Telegram bot conversations. Each item has a channel label:
**Telegram** or **App**. App conversations show the member's email. A support reply typed in the admin page appears in
the member's Support page thread. Telegram conversations still go back through the support bot as before.

## What was added
- `app/app_support.py`: member endpoints, all scoped to the signed-in user:
  - `GET /api/support/summary`: number of unread support replies for this member.
  - `GET /api/support/thread`: this member's own conversation with support.
  - `POST /api/support/messages`: send a message to support (plain text, 2000 characters, rate limited).
  - `POST /api/support/read`: mark support replies as read.
- `app/telegram_support_admin.py`: the admin list now merges Telegram and app conversations. New admin routes for app
  conversations: `GET /api/admin/telegram/app/{user_id}`, `POST /api/admin/telegram/app/{user_id}/read` and
  `POST /api/admin/telegram/app/send` (`{"user_id": 12, "body": "..."}`). Telegram routes are unchanged.
- `static/support.html`: the member's Support page (thread bubbles, reply box, send button, loading and error states,
  day separators, "new" hint, unread badge on the Support tab).
- `static/admin-telegram.html`: shows both channels with App / Telegram labels and switches the reply box text for app
  conversations.
- `static/auth.js`: adds the **Support** tab to the app navigation and its unread badge. The admin Telegram tab badge
  counts app conversations too, because `/api/admin/telegram/summary` now adds both channels.
- `migrations/2026_12_app_support.sql`: two new additive tables (`app_support_conversations`,
  `app_support_messages`), indexes and row-level security. The app also creates them itself on first use.
- `tests/test_app_support.py`: member endpoints, access control (a member cannot read another member's thread), admin
  merged list and replies for both channels.

## No new settings
This feature uses no new environment variables. It works without Telegram: if the support bot is not set up, app
messages still land in Admin > Telegram and admins can still answer them in the app.

## Limits and notes
- Every member endpoint filters by the signed-in user's id. The admin app endpoints require an admin account.
- Only plain text in the app. The pages show text, never HTML.
- Rate limit for a member: 8 messages a minute and 60 messages a day.
- A reply in an app conversation is stored in the member's thread. The Support page polls every 20 seconds and shows
  new replies; the Support tab in the navigation shows an unread badge.
- The Support page calls `POST /api/support/read` when it is open and the tab is visible.
- Tested on SQLite only. The SQL is portable PostgreSQL; check the first deploy against the live database.

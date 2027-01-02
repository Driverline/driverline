# Telegram customer support (separate support bot, Telegram Bot API)

Status: **code ready and tested on SQLite with a fake Bot API; not deployed; no credentials added.**

Customers write to the TradeLens support bot on Telegram. Telegram forwards each message to TradeLens at
`/api/telegram/support/webhook`. Admins read and answer it in **Admin > Telegram** (`/admin-telegram.html`). The reply
is sent back to the customer on Telegram through the support bot's `sendMessage` API.

The support bot is a **separate bot** from the existing TradeLens bots. Its token is `TELEGRAM_SUPPORT_BOT_TOKEN`.
Do **not** reuse `TELEGRAM_BOT_TOKEN` or `CONNECT_BOT_TOKEN`. The existing bot (`/api/telegram/webhook`,
`app/tg_bot.py`) is not changed.

## What was added
- `app/telegram_support.py`: webhook (POST `/api/telegram/support/webhook`), secret-header check, storage, unread count.
- `app/telegram_support_cloud.py`: settings, status, Bot API `sendMessage` and `setWebhook`.
- `app/telegram_support_admin.py`: admin list, thread, mark read, send, and `POST /api/admin/telegram/set-webhook`.
- `static/admin-telegram.html`: Admin > Telegram page (status line, Register webhook button, conversations, reply box).
- `app/main.py` and `static/auth.js`: wire the routes and the admin Telegram tab with an unread badge.
- `migrations/2026_12_telegram_support.sql`: two new tables (`tg_conversations`, `tg_messages`), indexes and row-level
  security. The app also creates them itself on first use. Additive and safe to repeat.
- `tests/test_telegram_support.py` and `tests/test_telegram_support_admin.py`: tests for the secret header, storage,
  dedupe, ignored updates, media labels, permissions, sending, failure, dry run, set-webhook and token safety.

## Environment variables (Render > Environment; never commit them)
| Variable | What it is |
|---|---|
| `TELEGRAM_SUPPORT_BOT_TOKEN` | Token of the **separate support bot**, from Telegram @BotFather. Not the existing bot's token. |
| `TELEGRAM_SUPPORT_WEBHOOK_SECRET` | Any random string you choose (A-Z a-z 0-9 _ -). Telegram sends it back in `X-Telegram-Bot-Api-Secret-Token` on each webhook call. |

Optional:
- `TELEGRAM_SUPPORT_DRY_RUN=1`: store incoming messages and record replies as "dry run" without calling Telegram.
- `TELEGRAM_SUPPORT_API_BASE` (default `https://api.telegram.org`).

If `TELEGRAM_SUPPORT_BOT_TOKEN` is the same as `TELEGRAM_BOT_TOKEN` or `CONNECT_BOT_TOKEN`, the app refuses to send and
the admin status line shows a set-up problem.

## Turn it on
1. Create the support bot with @BotFather and copy its token into `TELEGRAM_SUPPORT_BOT_TOKEN` in Render.
2. Set `TELEGRAM_SUPPORT_WEBHOOK_SECRET` in Render.
3. Open **Admin > Telegram** and press **Register webhook with Telegram**, or call
   `POST https://tradelens360ai.live/api/admin/telegram/set-webhook` as an admin. This calls Telegram's `setWebhook` for
   `https://tradelens360ai.live/api/telegram/support/webhook` with the secret token.
4. Send a Telegram message to the support bot. It should appear in Admin > Telegram. Open it and reply.

## Limits and notes
- Only private messages from people are stored. Channel posts, group chats, bots, edits and callbacks are ignored.
- Only text replies are sent. Photos and other items from customers are stored as caption + a short label (for example
  `Screenshot` + `[photo]`). The file itself is not downloaded.
- Telegram has no 24-hour reply window: an admin can reply at any time.
- A reply Telegram rejects is stored as "failed" with the error, so it stays visible in the thread.
- Webhook calls are refused unless the secret header matches. Without the secret the webhook only works in dry run.
- Tested on SQLite only. The SQL is portable PostgreSQL; check the first deploy against the live database.

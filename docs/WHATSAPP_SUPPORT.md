# WhatsApp customer support (Meta WhatsApp Business Cloud API)

Status: **code ready and tested on SQLite with a fake Graph API; not deployed; no credentials added.**

Customers write to the TradeLens support number on WhatsApp. Meta (WhatsApp Business Cloud API) forwards each message to
TradeLens at `/api/whatsapp/webhook`. Admins read and answer it in **Admin > WhatsApp** (`/admin-whatsapp.html`). The
reply is sent back to the customer on WhatsApp through the same Cloud API.

## What was added
- `app/whatsapp.py`: webhook verification (GET) and receive (POST), signature check, storage, unread count.
- `app/whatsapp_cloud.py`: settings, status, signature check, Graph API send.
- `app/whatsapp_admin.py`: admin list, thread, mark read, send; 24-hour window and optional approved template.
- `static/admin-whatsapp.html`: Admin > WhatsApp page (status line, conversations, reply box).
- `app/main.py` and `static/auth.js`: wire the routes and the admin WhatsApp tab with an unread badge.
- `migrations/2026_12_whatsapp_support.sql`: two new tables (`wa_conversations`, `wa_messages`), indexes and row-level
  security. The app also creates them itself on first use. Additive and safe to repeat.
- `tests/test_whatsapp.py` and `tests/test_whatsapp_admin.py`: tests for verification, signatures, storage, dedupe,
  statuses, permissions, sending, failure, dry run and the 24-hour window.

## What the owner needs to provide (set them in Render > Environment; never commit them)
| Variable | Where to get it |
|---|---|
| `WHATSAPP_PHONE_NUMBER_ID` | Meta App Dashboard > WhatsApp > API Setup: the **Phone Number ID** of the dedicated support number (not the phone number itself). |
| `WHATSAPP_WABA_ID` | Meta App Dashboard > WhatsApp > API Setup: **WhatsApp Business Account ID** (optional, shown on the admin status line). |
| `WHATSAPP_ACCESS_TOKEN` | Business Settings > Users > System Users: a **System User** with the app and the `whatsapp_business_messaging` permission, then **Generate token** (permanent). Give it the app and the WABA as assets. |
| `WHATSAPP_VERIFY_TOKEN` | Any random string the owner chooses (for example 32+ random characters). The same value goes into Meta's webhook setup. |
| `WHATSAPP_APP_SECRET` | Meta App Dashboard > App Settings > Basic: **App Secret**. Needed so TradeLens can check that webhook calls really come from Meta. |

Optional:
- `WHATSAPP_TEMPLATE_NAME` and `WHATSAPP_TEMPLATE_LANG` (default `en_US`): an approved template with **one body variable**
  (`{{1}}`), used when a reply is sent more than 24 hours after the customer's last message. Without it, replies after
  the 24-hour window are refused with a clear message.
- `WHATSAPP_DRY_RUN=1`: store incoming messages and record replies as "dry run" without calling Meta. Use it to try the
  page before the number and token are ready.
- `WHATSAPP_GRAPH_VERSION` (default `v21.0`) and `WHATSAPP_GRAPH_BASE` (default `https://graph.facebook.com`).

## Meta setup (one time)
1. Meta App Dashboard > WhatsApp > API Setup: the dedicated number must be added to the app and verified in the
   WhatsApp Business Account (Meta Business Settings > Accounts > WhatsApp Business Accounts).
2. Configuration > Webhook: Callback URL `https://tradelens360ai.live/api/whatsapp/webhook`, Verify token =
   `WHATSAPP_VERIFY_TOKEN`. Click Verify and save. Then subscribe to the **messages** webhook field.
3. Confirm the Health dashboard shows the app subscribed to the WABA and the phone number.
4. Send a WhatsApp message from a personal phone to the support number. It should appear in Admin > WhatsApp within a
   few seconds. Open it and reply; the reply should arrive on the phone.

## Deploy checklist
1. Deploy the code to Render (this repo, service that serves `tradelens360ai.live`).
2. Set the environment variables above in Render.
3. Run `python3 tests/test_whatsapp.py`, `test_whatsapp_admin.py`, `test_inbox.py` and `test_app_wiring.py`.
4. Complete the Meta webhook verification above.
5. Test one inbound message and one reply. Check Admin > WhatsApp shows "Connected" and the correct webhook URL.
6. Rollback: redeploy the previous commit. The new tables are harmless to the old code.

## Limits and notes
- Only text replies are sent. Media and other message kinds from customers are stored as a short label (for example
  `Screenshot` + `[image]`) so support sees them, but the attachment itself is not downloaded.
- WhatsApp allows a free-form reply only within 24 hours of the customer's last message. Later replies need an approved
  template (see above).
- A reply that Meta rejects is stored as "failed" with the error, so it stays visible in the thread.
- Webhook calls are refused unless their `X-Hub-Signature-256` matches `WHATSAPP_APP_SECRET`; without the secret the
  webhook only works when `WHATSAPP_DRY_RUN=1`.
- Tested on SQLite only. The SQL is portable PostgreSQL; check the first deploy against the live database.

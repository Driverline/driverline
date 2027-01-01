# WorldStreet Mastery Academy (Dec 2026)

A training academy sends its students to TradeLens. This adds (1) a tile on the Home page with two links, and (2) an "Academy student" tag that carries a few benefits. It is additive: 3 new tables, no change to existing tables, and any error falls back to the ordinary behaviour (no benefit).

## The Home tile (`static/index.html`)
- **Enrol in the Academy**: `https://academy.worldstreetgold.com/?ref=MUTUMO-SGPB`
- **Open a Deriv account (Academy link)**: `https://bit.ly/wmacademy`. This is the Academy's own Deriv partner link, shown as a plain link in a new tab. Nothing in TradeLens depends on it, records it, or rewards it.
- Disclosure under the tile (owner's facts, 15 Dec 2026): the Academy may pay TradeLens a referral commission if and only if the person enrols within 30 days of tapping the enrolment link; Deriv pays a commission to the link's owner (the Academy), NOT to TradeLens, for clients who sign up through the Deriv link. The text names TradeLens as recipient of the first and says "not to TradeLens" for the second. Also: the Academy is independent; Deriv has not approved or endorsed TradeLens; check Deriv is available where you live; not financial advice; high risk of loss. If the commission arrangement changes, the disclosure must change first.
- Students see their own status on the tile (`GET /api/academy/me`).

## Who is a student
Admin > **WorldStreet Mastery Academy** creates codes (`WMA-XXXXXXXX`, 1 to 200 at a time, 1 to 1000 uses each). Each is an ordinary FREE invite plus a row in `academy_invites`. Signing up with it (`auth.signup` -> `academy.on_signup`) creates an `academy_members` row. An admin can also tag an existing account by email, end a student's benefits, or restore them. Benefits last until an admin ends them.

## What a student gets (only while active)
| | Student | Everyone else (unchanged) |
|---|---|---|
| Notifications (push and Telegram alerts) | yes (`credits.entitled(user, "notify")`) | needs a plan |
| Free signal opens | 2 per UTC day, taken before any paid signal. Reopening the same signal is free. Still bound by the member's own daily limit | paid signals only (3 welcome signals once) |
| AI analyses | at least 2 a day (`auth._limit`); a free account already gets 3, so today nothing changes | 3 a day (free), as set |
| MT5, copy trading, auto-trading | **no change: they still need their own plan** | |

## Code touched
`app/academy.py` (new), `auth.py` (`_limit`, signup hook), `credits.py` (`entitled` notify), `signal_feed.py` (`budget_credits`, `open_signal`), `main.py` (tables + routes), `static/index.html`, `static/admin.html`, `tests/test_academy.py` (12 tests).

## Deriv review
Nothing here is tied to Deriv sign-up or tagging, so it does not reopen the closed "benefits tied to Deriv tagging" items in `PARTNER_PROGRAMME.md`. The partner programme stays Off/Review and is untouched. The Academy's Deriv link is a third party's link, not a TradeLens partner link.

## Switching off
Admin > End benefits (per student). To remove the tile, revert the `#wma` section of `index.html`. No environment variable is needed or added.

"""Signal alerts in Telegram for members who linked TradeLens Connect.

OFF unless CONNECT_ALERTS=1 (and Connect itself is on). It runs right AFTER the existing web-push alerts, with the same rules:
the member must be entitled to notifications, must have chosen alert styles, must be outside quiet hours, must not have reached
their daily limit, and gets at most one alert per signal. By default the existing signal_notifs table is shared, so a member whose
web push already went out is skipped, and one without a working web push gets the Telegram message instead. With
CONNECT_ALERTS_ALSO=1 Telegram keeps its own record (connect_alert_sent) and own daily count, so linked members get the Telegram
alert IN ADDITION to web push, and web push is never affected (signal_notifs is only read, not written, in that mode). The text never contains
trade levels; it points back to TradeLens, exactly like the web push. Nothing here changes any existing function or table.
"""
import json
import os
from contextlib import closing
from datetime import datetime, timezone

import httpx


def enabled() -> bool:
    from . import connect
    return os.environ.get("CONNECT_ALERTS") == "1" and bool(os.environ.get("CONNECT_SECRET")) and bool(connect._bot_token())


def also() -> bool:
    return os.environ.get("CONNECT_ALERTS_ALSO") == "1"


def images_on() -> bool:
    """The preview picture (no levels) goes with the alert only when CONNECT_ALERT_IMAGE=1."""
    return os.environ.get("CONNECT_ALERT_IMAGE") == "1"


_photo_ids: dict = {}      # signal id -> Telegram file_id, so the picture is uploaded once and then reused for every member


def _send_photo(chat_id: int, text: str, signal_id: int, image: bytes, markup) -> bool:
    """The alert as a picture with the same text as caption and the same button. False on any problem, and the caller falls back to plain text."""
    from . import connect
    data = {"chat_id": str(chat_id), "caption": text[:1000]}
    if markup:
        data["reply_markup"] = json.dumps(markup)
    fid = _photo_ids.get(signal_id)
    try:
        if fid:
            data["photo"] = fid
            r = httpx.post(f"https://api.telegram.org/bot{connect._bot_token()}/sendPhoto", data=data, timeout=15.0)
        else:
            r = httpx.post(f"https://api.telegram.org/bot{connect._bot_token()}/sendPhoto", data=data,
                           files={"photo": ("setup.png", image, "image/png")}, timeout=20.0)
    except httpx.HTTPError as e:
        print(f"[connect-alerts] photo failed: {type(e).__name__}", flush=True)
        return False
    if r.status_code != 200:
        return False
    if not fid:
        try:
            _photo_ids[signal_id] = r.json()["result"]["photo"][-1]["file_id"]
            if len(_photo_ids) > 200:
                _photo_ids.pop(next(iter(_photo_ids)))
        except Exception:
            pass
    return True


def _send(chat_id: int, text: str, signal_id: int = None, image: bytes = None) -> bool:
    """True when Telegram accepted the message. A member who blocked the bot is simply skipped. The URL (it holds the token) is never logged."""
    from . import connect
    body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    url = os.environ.get("CONNECT_MINIAPP_URL", "").strip()          # the same Mini App address the bot's own button uses
    if url.startswith("https://"):
        if signal_id:                                                 # the Mini App shows this one signal's card first
            url += ("&" if "?" in url else "?") + f"s={int(signal_id)}"
        body["reply_markup"] = {"inline_keyboard": [[{"text": "Open TradeLens", "web_app": {"url": url}}]]}
    if image and signal_id and _send_photo(chat_id, text, signal_id, image, body.get("reply_markup")):
        return True
    try:
        r = httpx.post(f"https://api.telegram.org/bot{connect._bot_token()}/sendMessage", json=body, timeout=10.0)
    except httpx.HTTPError as e:
        print(f"[connect-alerts] send failed: {type(e).__name__}", flush=True)
        return False
    return r.status_code == 200


def notify_new(signal_ids: list, sender=None) -> int:
    from . import connect, credits, push, signal_image
    from . import signal_feed as F
    pics: dict = {}
    connect.db().close()      # makes sure the link table exists
    sender, sent, both = sender or _send, 0, also()
    now = datetime.now(timezone.utc)
    with closing(F.db()) as con, closing(connect.db()) as cdb:
        links = [dict(r) for r in con.execute(
            "SELECT l.user_id, l.telegram_id, u.tier, u.paid_tier FROM telegram_links l JOIN users u ON u.id=l.user_id "
            "WHERE l.revoked_at IS NULL AND u.blocked=0").fetchall()]
        for sid in signal_ids:
            sig = con.execute("SELECT * FROM signals WHERE id=?", (sid,)).fetchone()
            if not sig:
                continue
            for link in links:
                uid = link["user_id"]
                user = {"id": uid, "tier": link["tier"], "paid_tier": link["paid_tier"]}
                if not credits.entitled(user, "notify"):
                    continue
                p = F._prefs(con, uid)
                if sig["style"] not in (p.get("notify_styles") or "").split(",") or push._quiet(p, now):
                    continue
                if F.budget(con, user)["paused"]:
                    continue
                today = F._today()
                book = cdb if both else con
                table = "connect_alert_sent" if both else "signal_notifs"
                done = book.execute(f"SELECT COUNT(*) AS c FROM {table} WHERE user_id=? AND day=?", (uid, today)).fetchone()["c"]
                if done >= p["limit"] or book.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND signal_id=?", (uid, sid)).fetchone():
                    continue
                name = F.INSTRUMENTS.get(sig["instrument"], ("", sig["instrument"]))[1]
                text = (f"{sig['style'].capitalize()} setup: {name}\n"
                        f"{'BUY' if sig['direction'] > 0 else 'SELL'} setup, risk {sig['risk']}. Open TradeLens to see the levels. "
                        "Track and close your trades; never leave them unattended.")
                img = None
                if sender is _send and images_on():
                    if sid not in pics:                      # drawn once per signal, however many members get it
                        pics[sid] = signal_image.render(sig, name)
                    img = pics[sid]
                try:
                    ok = sender(link["telegram_id"], text, sid, img) if sender is _send else sender(link["telegram_id"], text)
                except Exception as e:
                    print(f"[connect-alerts] send failed: {type(e).__name__}", flush=True)
                    continue
                if not ok:
                    continue
                if both:
                    cdb.execute("INSERT INTO connect_alert_sent(user_id,signal_id,day,sent_at) VALUES(?,?,?,?)",
                                (uid, sid, today, int(now.timestamp())))
                    cdb.commit()
                else:
                    con.execute("INSERT INTO signal_notifs(user_id,signal_id,day) VALUES(?,?,?)", (uid, sid, today))
                    con.commit()
                sent += 1
    return sent

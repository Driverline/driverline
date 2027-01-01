"""TradeLens Executive Club: membership, tiers, invitations, agreements and the equity policy.

An invitation-only membership programme inside TradeLens. Nothing here changes ordinary TradeLens accounts,
signal credits, the wallet or subscriptions: every table is new (ec_*), every fee travels through the existing
billing orders and this module only answers Executive Club questions.

  * Tiers (non-overlapping): Executive ($500 fee, equity $10,000 to under $50,000, 50/50 share),
    Elite ($1,000, $50,000 to under $150,000, 60/40) and Sovereign ($1,500, $150,000 to $500,000, 70/30).
    The first number of each share is the member's part of eligible profit; the second is TradeLens' part.
  * Invitations are for existing TradeLens accounts only. An administrator issues founding invitations; an active
    member may refer another existing account. Every invitation has one code, one issuer, a tier and an expiry.
    It can be used once, revoked or expired, and an administrator always makes the final decision on the application.
  * The registration fee is a one-time payment that covers setup and risk management for one year. It is separate
    from both AI trading billing options and includes no AI service fee.
  * Feature flag: ec_settings 'mode' = off | admin | pilot | public. Off is the default and closes everything.
  * Additive: own tables (mirrored by migrations/2026_12_executive_club.sql); existing code only calls in at the
    few hooks in credits.py, ea.py, autotrade.py, rewards.py, nowpay.py and naira.py.
"""
import math
import os
import secrets
import time
from contextlib import closing

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import auth, dbx

TIERS = {
    "executive": {"label": "Executive", "fee_usd": 500, "min_cents": 1_000_000, "max_cents": 5_000_000,
                  "member_pct": 0.50, "firm_pct": 0.50},
    "elite": {"label": "Elite", "fee_usd": 1000, "min_cents": 5_000_000, "max_cents": 15_000_000,
              "member_pct": 0.60, "firm_pct": 0.40},
    "sovereign": {"label": "Sovereign", "fee_usd": 1500, "min_cents": 15_000_000, "max_cents": 50_000_000,
                  "member_pct": 0.70, "firm_pct": 0.30},
}
TIER_ORDER = ("executive", "elite", "sovereign")
MODES = ("off", "admin", "pilot", "public")
STATUSES = ("applied", "approved", "active", "suspended", "ended", "rejected")
FEE_YEAR = 365 * 86400
INVITE_DAYS_DEFAULT = 14
INVITE_DAYS_MAX = 90
MEMBER_REFERRALS_MAX = 5

SCHEMA = """
    CREATE TABLE IF NOT EXISTS ec_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS ec_members(id {ID}, user_id INTEGER UNIQUE NOT NULL, tier TEXT, status TEXT NOT NULL,
        invite_id BIGINT, referred_by INTEGER, approved_equity_cents BIGINT, fee_paid_at BIGINT, fee_expires_at BIGINT,
        approved_by INTEGER, approved_at BIGINT, activated_at BIGINT, suspended_at BIGINT, ended_at BIGINT, status_note TEXT,
        created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_ec_members_status ON ec_members(status);
    CREATE TABLE IF NOT EXISTS ec_invitations(id {ID}, code TEXT UNIQUE NOT NULL, issuer_id INTEGER NOT NULL,
        issuer_type TEXT NOT NULL, tier TEXT NOT NULL, target_user_id INTEGER, target_email TEXT, note TEXT,
        status TEXT NOT NULL DEFAULT 'pending', created_at BIGINT NOT NULL, expires_at BIGINT NOT NULL,
        used_by INTEGER, used_at BIGINT, revoked_by INTEGER, revoked_at BIGINT, revoked_reason TEXT, member_id BIGINT);
    CREATE INDEX IF NOT EXISTS ix_ec_invitations_status ON ec_invitations(status, expires_at);
    CREATE INDEX IF NOT EXISTS ix_ec_invitations_target ON ec_invitations(target_user_id);
    CREATE TABLE IF NOT EXISTS ec_invitation_events(id {ID}, invite_id BIGINT, member_id BIGINT, user_id INTEGER,
        actor_id INTEGER, action TEXT NOT NULL, detail TEXT, created_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS ec_audit(id {ID}, user_id INTEGER, member_id BIGINT, actor_id INTEGER,
        action TEXT NOT NULL, detail TEXT, created_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS ec_agreements(id {ID}, kind TEXT NOT NULL, version TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at BIGINT NOT NULL, UNIQUE(kind, version));
    CREATE TABLE IF NOT EXISTS ec_acceptances(id {ID}, user_id INTEGER NOT NULL, kind TEXT NOT NULL, version TEXT NOT NULL,
        agreement_id BIGINT, accepted_at BIGINT NOT NULL, ip TEXT, UNIQUE(user_id, kind, version));
    CREATE TABLE IF NOT EXISTS ec_equity_events(id {ID}, member_id BIGINT NOT NULL, account_id BIGINT, kind TEXT NOT NULL,
        approved_equity_cents BIGINT, observed_equity_cents BIGINT, source TEXT, note TEXT, actor_id INTEGER, created_at BIGINT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_ec_equity_member ON ec_equity_events(member_id, created_at);
    CREATE INDEX IF NOT EXISTS ix_ec_equity_account ON ec_equity_events(account_id, created_at);
    CREATE TABLE IF NOT EXISTS ec_accounts(id {ID}, member_id BIGINT NOT NULL, user_id INTEGER NOT NULL,
        ea_account_id BIGINT UNIQUE NOT NULL, login TEXT, server TEXT, currency TEXT, status TEXT NOT NULL DEFAULT 'linked',
        billing_mode TEXT, linked_at BIGINT NOT NULL, linked_by INTEGER, billing_since BIGINT, last_report_at BIGINT,
        updated_at BIGINT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_ec_accounts_member ON ec_accounts(member_id);
    CREATE TABLE IF NOT EXISTS ec_payments(id {ID}, member_id BIGINT NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
        product TEXT, order_id BIGINT, ref TEXT, amount_cents BIGINT NOT NULL, method TEXT, period_start BIGINT, period_id BIGINT,
        admin_id INTEGER, created_at BIGINT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_payments_order ON ec_payments(order_id) WHERE order_id IS NOT NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_payments_reg ON ec_payments(member_id) WHERE kind = 'registration';
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_payments_q ON ec_payments(member_id, period_start) WHERE kind = 'quarterly';
    CREATE TABLE IF NOT EXISTS ec_service_periods(id {ID}, member_id BIGINT NOT NULL, user_id INTEGER NOT NULL,
        account_id BIGINT, kind TEXT NOT NULL, starts_at BIGINT NOT NULL, ends_at BIGINT NOT NULL, fee_cents BIGINT NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active', order_id BIGINT, created_at BIGINT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_service_periods ON ec_service_periods(member_id, kind, starts_at);
    CREATE TABLE IF NOT EXISTS ec_ps_ledger(id {ID}, account_id BIGINT NOT NULL, member_id BIGINT NOT NULL,
        deal_id TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT, profit_cents BIGINT NOT NULL DEFAULT 0,
        commission_cents BIGINT NOT NULL DEFAULT 0, swap_cents BIGINT NOT NULL DEFAULT 0, net_cents BIGINT NOT NULL,
        closed_at BIGINT, note TEXT, admin_id INTEGER, created_at BIGINT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_ps_ledger_deal ON ec_ps_ledger(account_id, deal_id);
    CREATE INDEX IF NOT EXISTS ix_ec_ps_ledger_acct ON ec_ps_ledger(account_id, closed_at);
    CREATE TABLE IF NOT EXISTS ec_highwater(account_id INTEGER PRIMARY KEY, member_id BIGINT NOT NULL, hwm_cents BIGINT NOT NULL DEFAULT 0,
        updated_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS ec_ps_periods(id {ID}, account_id BIGINT NOT NULL, member_id BIGINT NOT NULL,
        starts_at BIGINT NOT NULL, ends_at BIGINT NOT NULL, status TEXT NOT NULL DEFAULT 'open', start_equity_cents BIGINT,
        realized_net_cents BIGINT, eligible_profit_cents BIGINT, firm_share_cents BIGINT, member_share_cents BIGINT,
        hwm_start_cents BIGINT, hwm_end_cents BIGINT, firm_pct DOUBLE PRECISION, member_pct DOUBLE PRECISION,
        settled_at BIGINT, settled_by INTEGER, reference TEXT, note TEXT, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_ps_periods ON ec_ps_periods(account_id, starts_at);
    CREATE INDEX IF NOT EXISTS ix_ec_ps_periods_status ON ec_ps_periods(status, ends_at);
    CREATE TABLE IF NOT EXISTS ec_events(id {ID}, title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'event',
        description TEXT, location TEXT, starts_at BIGINT, ends_at BIGINT, capacity INTEGER, min_tier TEXT,
        status TEXT NOT NULL DEFAULT 'draft', created_by INTEGER, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
    CREATE TABLE IF NOT EXISTS ec_event_applications(id {ID}, event_id BIGINT NOT NULL, member_id BIGINT NOT NULL,
        user_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'applied', note TEXT, decided_by INTEGER, created_at BIGINT NOT NULL,
        decided_at BIGINT, UNIQUE(event_id, user_id));
    CREATE TABLE IF NOT EXISTS ec_rofr_offers(id {ID}, member_id BIGINT, user_id INTEGER, title TEXT NOT NULL, detail TEXT,
        min_tier TEXT, status TEXT NOT NULL DEFAULT 'open', admin_id INTEGER, note TEXT, created_at BIGINT NOT NULL,
        decided_at BIGINT, closes_at BIGINT)"""

AGREEMENT_VERSION = "2026-12-v2"
AGREEMENTS = {
    "membership_terms": ("Executive Club membership terms", (
        "TradeLens Executive Club is an invitation-only membership for existing TradeLens account holders. "
        "Membership is personal and cannot be transferred or sold. An invitation code can be used once and only by the "
        "TradeLens account it was issued for. An administrator makes the final decision on every application. "
        "Membership may be suspended or ended for a breach of these terms, for misuse of the programme or where the law requires it. "
        "The registration fee is a one-time payment that covers setup and risk management for one year. It is separate from the "
        "quarterly AI service fee and from profit sharing, and it includes no AI service fee. All fees are quoted in US dollars.")),
    "risk_disclosure": ("Risk disclosure (no guaranteed returns)", (
        "Trading foreign exchange, metals, indices and synthetic instruments carries a high level of risk. You can lose some or all "
        "of your capital. TradeLens does not guarantee any return, profit or result. No target, ambition, illustration or example, "
        "including any mention of a 300% monthly ambition, is a promise, forecast or expectation of what you will earn. "
        "Past performance and simulated results do not predict future results. AI analysis, signals, risk tools and AutoTrading "
        "can be wrong, can fail or can be unavailable. You alone decide whether to take any trade. "
        "TradeLens does not hold your broker money, does not manage your account and never withdraws money from your broker account. "
        "You must withdraw profits above your approved operating equity as required and report them for profit-share billing. "
        "Only trade money you can afford to lose.")),
    "fee_billing": ("Quarterly AI fee (Option A) terms", (
        "Option A is a quarterly AI service fee equal to 15% of your approved equity at the start of the quarter. It is paid upfront "
        "for that calendar quarter. You keep 100% of profits made while the fee period is active. When the quarter ends, the fee period "
        "simply expires: your membership and your MT5 connection are not ended, removed or changed by that expiry. "
        "To use Option A for a new quarter you pay the fee for that quarter. Fees already paid for a started quarter are not refunded. "
        "Option A and Option B (profit sharing) are mutually exclusive: a member can accept the terms of only one option and cannot switch to the other.")),
    "profit_share": ("Profit sharing (Option B) terms", (
        "Option B charges a share of your realized eligible net profits, settled for each calendar quarter on statements. "
        "Eligible net profit is the sum of closed-trade profit, commission and swap in the period, after recovering all earlier losses "
        "since the high-water mark. No share is charged until the high-water mark is exceeded. The member share by tier is 50% "
        "(Executive), 60% (Elite) or 70% (Sovereign); TradeLens receives the rest. Statements and the ledger are available to you. "
        "You pay the TradeLens share shown on a statement. Fees are never taken from your TradeLens wallet or signal balance. "
        "Option A and Option B are mutually exclusive: a member can accept the terms of only one option and cannot switch to the other. "
        "No return is guaranteed under either option.")),
    "mt5_authorization": ("MT5 account linking and reporting", (
        "To join the Executive Club and use AI trading billing you link a live MT5 account held with your own broker, in US dollars. "
        "Demo accounts and accounts in other currencies cannot be linked. You authorise the TradeLens Companion EA to report account "
        "balance, equity, open positions and closed trades (including profit, commission and swap) for risk checks, statements and "
        "billing. TradeLens never trades for you without your instruction and never requests or performs a broker withdrawal.")),
    "events_terms": ("Events and opportunities", (
        "Executive Club events and business opportunities are offered to members at the discretion of TradeLens. Places are limited "
        "and an application does not guarantee a place. Some opportunities may carry a right of first refusal for eligible members. "
        "Nothing in an event or opportunity is investment advice or a promise of profit.")),
}
REQUIRED_AT_APPLICATION = ("membership_terms", "risk_disclosure")


def _now() -> int:
    return int(time.time())


def _seed(con):
    """Mode off by default; every agreement gets its current version once."""
    con.execute("INSERT INTO ec_settings(key,value) VALUES('mode','off') ON CONFLICT(key) DO NOTHING")
    now = _now()
    for kind, (title, body) in AGREEMENTS.items():
        con.execute("INSERT INTO ec_agreements(kind,version,title,body,active,created_at) VALUES(?,?,?,?,1,?) "
                    "ON CONFLICT(kind,version) DO NOTHING", (kind, AGREEMENT_VERSION, title, body, now))


def _migrate(con):
    _seed(con)


def db():
    auth.db().close()
    return dbx.connect("execclub", SCHEMA, _migrate)


def _put(con, key: str, value: str):
    con.execute("INSERT INTO ec_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def mode(con=None) -> str:
    try:
        if con is None:
            with closing(db()) as c:
                return mode(c)
        r = con.execute("SELECT value FROM ec_settings WHERE key='mode'").fetchone()
        return r["value"] if r and r["value"] in MODES else "off"
    except Exception as e:
        print(f"[execclub] could not read mode: {type(e).__name__}", flush=True)
        return "off"


def allowed(user: dict, con=None) -> bool:
    """May this account see and use the Executive Club in the current mode?"""
    m = mode(con)
    if m == "off":
        return False
    if m == "public":
        return True
    if not user:
        return False
    if user.get("tier") == "admin":
        return True
    if m == "admin":
        return False
    if user.get("tier") == "member":
        return True
    if con is None:
        with closing(db()) as c:
            return allowed(user, c)
    if con.execute("SELECT 1 FROM ec_members WHERE user_id=?", (user["id"],)).fetchone():
        return True
    return bool(con.execute("SELECT 1 FROM ec_invitations WHERE target_user_id=? AND status='pending' AND expires_at>?",
                            (user["id"], _now())).fetchone())


def require_allowed(user: dict, con=None):
    if not allowed(user, con):
        raise HTTPException(403, "The Executive Club is not open to you yet")


# ---------------------------------------------------------------- tiers and equity policy
def tier_public() -> list:
    out = []
    for k in TIER_ORDER:
        t = TIERS[k]
        out.append({"key": k, "label": t["label"], "registration_fee_usd": t["fee_usd"],
                    "min_equity_usd": t["min_cents"] / 100.0, "max_equity_usd": t["max_cents"] / 100.0,
                    "max_exclusive": k != "sovereign",
                    "member_share_pct": int(round(t["member_pct"] * 100)), "firm_share_pct": int(round(t["firm_pct"] * 100)),
                    "share_label": f"{int(round(t['member_pct'] * 100))}/{int(round(t['firm_pct'] * 100))}"})
    return out


def tier_for_equity(cents) -> str | None:
    """The tier an approved equity (whole cents) belongs to, or None when it fits no tier."""
    try:
        c = int(cents)
    except (TypeError, ValueError):
        return None
    for k in TIER_ORDER:
        t = TIERS[k]
        if c >= t["min_cents"] and (c <= t["max_cents"] if k == "sovereign" else c < t["max_cents"]):
            return k
    return None


def validate_equity(tier: str, cents: int, now=None):
    """Server-side enforcement of the tier boundaries. Raises 422 with a clear reason."""
    if tier not in TIERS:
        raise HTTPException(422, "Choose a tier: executive, elite or sovereign")
    t = TIERS[tier]
    if tier_for_equity(cents) != tier:
        hi = f"under ${t['max_cents'] / 100:,.0f}" if tier != "sovereign" else f"up to ${t['max_cents'] / 100:,.0f}"
        raise HTTPException(422, f"{t['label']} approved equity must be ${t['min_cents'] / 100:,.0f} to {hi}")
    return cents


def usd_to_cents(v) -> int:
    if isinstance(v, bool) or v is None:
        raise HTTPException(422, "Enter the amount in US dollars")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise HTTPException(422, "Enter the amount in US dollars")
    if not math.isfinite(x) or x <= 0 or x > 100_000_000:
        raise HTTPException(422, "Enter a positive amount in US dollars")
    return int(round(x * 100))


def cents_to_usd(c) -> float | None:
    return None if c is None else round(int(c) / 100.0, 2)


def tier_rank(tier) -> int:
    return TIER_ORDER.index(tier) if tier in TIER_ORDER else -1


# ---------------------------------------------------------------- members
def member_by_user(con, uid: int):
    r = con.execute("SELECT * FROM ec_members WHERE user_id=?", (uid,)).fetchone()
    return dict(r) if r else None


def member_by_id(con, mid):
    r = con.execute("SELECT * FROM ec_members WHERE id=?", (mid,)).fetchone()
    return dict(r) if r else None


def fee_current(m, now=None) -> bool:
    if not m or not m.get("fee_paid_at"):
        return False
    exp = m.get("fee_expires_at")
    return bool(exp and int(exp) > (now or _now()))


def is_active(m, now=None) -> bool:
    """Active membership: approved, registration fee paid and the one-year cover still current."""
    return bool(m and m.get("status") == "active" and fee_current(m, now))


def effective_status(m, now=None) -> str:
    if m.get("status") == "active" and not fee_current(m, now):
        return "expired"
    return m.get("status")


def can_report(user: dict, con=None) -> bool:
    """An Executive Club member may connect/report MT5 while approved or active (needed to verify the live USD account)."""
    if con is None:
        with closing(db()) as c:
            return can_report(user, c)
    m = member_by_user(con, user["id"])
    return bool(m and m.get("status") in ("approved", "active"))


def member_public(con, m: dict, now=None) -> dict:
    now = now or _now()
    return {"id": m["id"], "user_id": m["user_id"], "tier": m["tier"],
            "tier_label": (TIERS.get(m["tier"]) or {}).get("label", m["tier"]),
            "status": m["status"], "effective_status": effective_status(m, now),
            "approved_equity_usd": cents_to_usd(m["approved_equity_cents"]),
            "fee_paid": bool(m["fee_paid_at"]), "fee_paid_at": m["fee_paid_at"], "fee_expires_at": m["fee_expires_at"],
            "fee_current": fee_current(m, now), "approved_at": m["approved_at"], "activated_at": m["activated_at"],
            "status_note": m.get("status_note") or "", "created_at": m["created_at"], "updated_at": m["updated_at"]}


def audit(con, actor_id, action: str, detail: str = "", user_id=None, member_id=None, now=None):
    con.execute("INSERT INTO ec_audit(user_id,member_id,actor_id,action,detail,created_at) VALUES(?,?,?,?,?,?)",
                (user_id, member_id, actor_id, action, str(detail or "")[:500], now or _now()))


def invite_event(con, invite_id, action: str, detail: str = "", user_id=None, member_id=None, actor_id=None, now=None):
    con.execute("INSERT INTO ec_invitation_events(invite_id,member_id,user_id,actor_id,action,detail,created_at) VALUES(?,?,?,?,?,?,?)",
                (invite_id, member_id, user_id, actor_id, action, str(detail or "")[:400], now or _now()))


def _user_by_email(con, email: str):
    r = con.execute("SELECT * FROM users WHERE lower(email)=?", (str(email or "").strip().lower(),)).fetchone()
    return dict(r) if r else None


# ---------------------------------------------------------------- agreements
def current_agreements(con) -> list:
    rows = con.execute("SELECT * FROM ec_agreements WHERE active=1 ORDER BY kind, id DESC").fetchall()
    seen, out = set(), []
    for r in rows:
        if r["kind"] in seen:
            continue
        seen.add(r["kind"])
        out.append({"id": r["id"], "kind": r["kind"], "version": r["version"], "title": r["title"], "body": r["body"]})
    return out


def accepted_kinds(con, uid: int) -> set:
    """Agreements this user has accepted in their current form. An acceptance of an earlier version still counts when
    the agreement text is identical, so a version bump for one agreement does not invalidate the others."""
    current = {a["kind"]: a for a in current_agreements(con)}
    rows = con.execute("SELECT a.kind, a.version, g.body FROM ec_acceptances a "
                       "LEFT JOIN ec_agreements g ON g.kind=a.kind AND g.version=a.version WHERE a.user_id=?", (uid,)).fetchall()
    out = set()
    for r in rows:
        cur = current.get(r["kind"])
        if not cur:
            continue
        if r["version"] == cur["version"] or (r["body"] is not None and r["body"] == cur["body"]):
            out.add(r["kind"])
    return out


def accept_agreement(con, user: dict, kind: str, ip: str = "") -> dict:
    current = {a["kind"]: a for a in current_agreements(con)}
    if kind not in current:
        raise HTTPException(422, "Unknown agreement")
    if kind in ("fee_billing", "profit_share"):
        other = "profit_share" if kind == "fee_billing" else "fee_billing"
        if other in accepted_kinds(con, user["id"]):
            raise HTTPException(409, "You already accepted the terms of the other billing option. Option A and Option B are "
                                     "mutually exclusive: a member can accept the terms of only one of them.")
    a = current[kind]
    con.execute("INSERT INTO ec_acceptances(user_id,kind,version,agreement_id,accepted_at,ip) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(user_id,kind,version) DO NOTHING", (user["id"], kind, a["version"], a["id"], _now(), str(ip or "")[:60]))
    audit(con, user["id"], "agreement_accepted", f"{kind} {a['version']}", user_id=user["id"])
    return a


def require_accepted(con, uid: int, kinds):
    have = accepted_kinds(con, uid)
    missing = [k for k in kinds if k not in have]
    if missing:
        raise HTTPException(409, "Please accept the Executive Club agreements first: " + ", ".join(missing))


# ---------------------------------------------------------------- invitations
def _new_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "EC-" + "".join(secrets.choice(alphabet) for _ in range(10))


def invite_url(request, code: str) -> str:
    base = os.environ.get("DRIVERLINE_BASE_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
    return f"{base}/executive.html?invite={code}"


def refresh_invitations(con, now=None):
    now = now or _now()
    con.execute("UPDATE ec_invitations SET status='expired' WHERE status='pending' AND expires_at<=?", (now,))


def create_invitation(con, issuer: dict, tier: str, target_email: str, issuer_type: str = "admin",
                      target_user_id=None, expires_days=None, note: str = "", now=None) -> dict:
    """Create one single-use invitation for an EXISTING TradeLens account. Returns the invitation row."""
    now = now or _now()
    if issuer_type not in ("admin", "member"):
        raise HTTPException(422, "Invalid issuer")
    if issuer_type == "admin" and issuer.get("tier") != "admin":
        raise HTTPException(403, "Admin only")
    if issuer_type == "member":                              # a referral always carries the referring member's tier
        im = member_by_user(con, issuer["id"])
        if not is_active(im, now):
            raise HTTPException(403, "Only active Executive Club members can refer another account")
        tier = im["tier"]
    if tier not in TIERS:
        raise HTTPException(422, "Choose a tier: executive, elite or sovereign")
    email = str(target_email or "").strip().lower()
    target = None
    if target_user_id is not None:
        r = con.execute("SELECT * FROM users WHERE id=?", (target_user_id,)).fetchone()
        target = dict(r) if r else None
        if target and not email:
            email = target["email"].lower()
    elif email:
        target = _user_by_email(con, email)
    if not target:
        raise HTTPException(404, "No TradeLens account uses that email. Invitations are for existing TradeLens accounts only.")
    if target.get("blocked"):
        raise HTTPException(409, "That TradeLens account is disabled")
    if issuer_type == "member" and target["id"] == issuer["id"]:
        raise HTTPException(422, "You cannot refer your own account")
    existing = member_by_user(con, target["id"])
    if existing and existing["status"] != "rejected":
        raise HTTPException(409, "That account already has an Executive Club record")
    if issuer_type == "member":
        n = con.execute("SELECT COUNT(*) AS c FROM ec_invitations WHERE issuer_id=? AND issuer_type='member' AND status='pending' AND expires_at>?",
                        (issuer["id"], now)).fetchone()["c"]
        if n >= MEMBER_REFERRALS_MAX:
            raise HTTPException(429, "You already have the maximum number of open referrals")
    try:
        days = int(expires_days) if expires_days not in (None, "") else INVITE_DAYS_DEFAULT
    except (TypeError, ValueError):
        raise HTTPException(422, "expires_days must be a number of days")
    if not 1 <= days <= INVITE_DAYS_MAX:
        raise HTTPException(422, f"An invitation must last between 1 and {INVITE_DAYS_MAX} days")
    note = str(note or "").strip()[:200]
    for _ in range(6):
        code = _new_code()
        try:
            iid = con.insert("INSERT INTO ec_invitations(code,issuer_id,issuer_type,tier,target_user_id,target_email,note,status,"
                             "created_at,expires_at) VALUES(?,?,?,?,?,?,?,'pending',?,?)",
                             (code, issuer["id"], issuer_type, tier, target["id"], email, note, now, now + days * 86400))
            invite_event(con, iid, "created", f"{issuer_type} invitation for {email}, {tier}, {days} days", user_id=target["id"], actor_id=issuer["id"], now=now)
            audit(con, issuer["id"], "invitation_created", f"{issuer_type} {tier} for user {target['id']}, expires in {days}d",
                  user_id=target["id"], now=now)
            return dict(con.execute("SELECT * FROM ec_invitations WHERE id=?", (iid,)).fetchone())
        except Exception as e:
            if not dbx.is_duplicate(e):
                raise
            con.raw.rollback()
    raise HTTPException(503, "Could not create the invitation. Please try again.")


def invite_public(r, request=None) -> dict:
    d = {"id": r["id"], "code": r["code"], "tier": r["tier"], "issuer_type": r["issuer_type"], "issuer_id": r["issuer_id"],
         "target_email": r.get("target_email"), "note": r.get("note") or "", "status": r["status"],
         "created_at": r["created_at"], "expires_at": r["expires_at"], "used_at": r.get("used_at"),
         "revoked_at": r.get("revoked_at"), "revoked_reason": r.get("revoked_reason") or ""}
    if request is not None:
        d["link"] = invite_url(request, r["code"])
    return d


def redeem_invitation(con, user: dict, code: str, now=None) -> dict:
    """Use one invitation. Requires the signed-in TradeLens account it was issued for. A code can be used once."""
    now = now or _now()
    refresh_invitations(con, now)
    code = str(code or "").strip().upper()
    if not code:
        raise HTTPException(422, "Enter your invitation code")
    inv = con.execute("SELECT * FROM ec_invitations WHERE upper(code)=?", (code,)).fetchone()
    if not inv:
        raise HTTPException(404, "Invitation not found. Check the code and try again.")
    if inv["status"] == "used":
        raise HTTPException(409, "This invitation has already been used")
    if inv["status"] == "revoked":
        raise HTTPException(409, "This invitation was revoked")
    if inv["status"] == "expired" or inv["expires_at"] <= now:
        raise HTTPException(410, "This invitation has expired")
    if inv["target_user_id"] is not None and inv["target_user_id"] != user["id"]:
        raise HTTPException(403, "This invitation belongs to a different TradeLens account")
    existing = member_by_user(con, user["id"])
    if existing and existing["status"] != "rejected":
        raise HTTPException(409, "You already have an Executive Club membership or application")
    cur = con.execute("UPDATE ec_invitations SET status='used', used_by=?, used_at=? WHERE id=? AND status='pending'",
                      (user["id"], now, inv["id"]))
    if cur.rowcount != 1:
        con.raw.rollback()
        raise HTTPException(409, "This invitation has already been used")
    referred_by = inv["issuer_id"] if inv["issuer_type"] == "member" else None
    if existing:
        con.execute("UPDATE ec_members SET tier=?, status='applied', invite_id=?, referred_by=?, approved_equity_cents=NULL, "
                    "fee_paid_at=NULL, fee_expires_at=NULL, approved_by=NULL, approved_at=NULL, activated_at=NULL, suspended_at=NULL, "
                    "ended_at=NULL, status_note=NULL, updated_at=? WHERE id=?",
                    (inv["tier"], inv["id"], referred_by, now, existing["id"]))
        mid = existing["id"]
    else:
        mid = con.insert("INSERT INTO ec_members(user_id,tier,status,invite_id,referred_by,created_at,updated_at) "
                         "VALUES(?,?,'applied',?,?,?,?)", (user["id"], inv["tier"], inv["id"], referred_by, now, now))
    con.execute("UPDATE ec_invitations SET member_id=? WHERE id=?", (mid, inv["id"]))
    invite_event(con, inv["id"], "redeemed", f"used by user {user['id']}", user_id=user["id"], member_id=mid, actor_id=user["id"], now=now)
    audit(con, user["id"], "invitation_redeemed", f"invite {inv['id']}, tier {inv['tier']}", user_id=user["id"], member_id=mid, now=now)
    return member_by_id(con, mid)


# ---------------------------------------------------------------- admin membership actions
def approve_application(con, actor: dict, member_id: int, equity_cents: int, tier=None, note: str = "", now=None) -> dict:
    now = now or _now()
    m = member_by_id(con, member_id)
    if not m:
        raise HTTPException(404, "Application not found")
    if m["status"] != "applied":
        raise HTTPException(409, "Only a new application can be approved")
    tier = tier or m["tier"]
    validate_equity(tier, equity_cents)
    require_accepted(con, m["user_id"], REQUIRED_AT_APPLICATION)
    con.execute("UPDATE ec_members SET tier=?, status='approved', approved_equity_cents=?, approved_by=?, approved_at=?, "
                "status_note=?, updated_at=? WHERE id=? AND status='applied'",
                (tier, equity_cents, actor["id"], now, str(note or "")[:300], now, member_id))
    con.execute("INSERT INTO ec_equity_events(member_id,kind,approved_equity_cents,source,note,actor_id,created_at) "
                "VALUES(?,'approved',?,'admin',?,?,?)", (member_id, equity_cents, str(note or "")[:200], actor["id"], now))
    audit(con, actor["id"], "application_approved", f"tier {tier}, equity {cents_to_usd(equity_cents)} usd", user_id=m["user_id"], member_id=member_id, now=now)
    return member_by_id(con, member_id)


def _simple_status(con, actor, member_id, action, allowed_from, to_status, note="", now=None):
    now = now or _now()
    m = member_by_id(con, member_id)
    if not m:
        raise HTTPException(404, "Member not found")
    if m["status"] not in allowed_from:
        raise HTTPException(409, f"This member is {m['status']} and cannot be changed this way")
    sets, args = ["status=?", "updated_at=?"], [to_status, now]
    if to_status == "suspended":
        sets.append("suspended_at=?")
        args.append(now)
    if to_status == "ended":
        sets.append("ended_at=?")
        args.append(now)
    if note:
        sets.append("status_note=?")
        args.append(str(note)[:300])
    con.execute(f"UPDATE ec_members SET {', '.join(sets)} WHERE id=?", (*args, member_id))
    audit(con, actor["id"], action, str(note or ""), user_id=m["user_id"], member_id=member_id, now=now)
    return member_by_id(con, member_id)


def reject_application(con, actor, member_id, note="", now=None):
    return _simple_status(con, actor, member_id, "application_rejected", ("applied",), "rejected", note, now)


def suspend_member(con, actor, member_id, note="", now=None):
    return _simple_status(con, actor, member_id, "member_suspended", ("active",), "suspended", note, now)


def reactivate_member(con, actor, member_id, note="", now=None):
    return _simple_status(con, actor, member_id, "member_reactivated", ("suspended",), "active", note, now)


def end_member(con, actor, member_id, note="", now=None):
    return _simple_status(con, actor, member_id, "member_ended", ("approved", "active", "suspended"), "ended", note, now)


def set_equity(con, actor: dict, member_id: int, equity_cents: int, note: str = "", now=None) -> dict:
    now = now or _now()
    m = member_by_id(con, member_id)
    if not m:
        raise HTTPException(404, "Member not found")
    if m["status"] in ("rejected", "ended"):
        raise HTTPException(409, f"A {m['status']} membership cannot change equity")
    validate_equity(m["tier"], equity_cents)          # the tier's maximum and minimum are enforced here
    con.execute("UPDATE ec_members SET approved_equity_cents=?, updated_at=? WHERE id=?", (equity_cents, now, member_id))
    con.execute("INSERT INTO ec_equity_events(member_id,kind,approved_equity_cents,source,note,actor_id,created_at) "
                "VALUES(?,'adjustment',?,'admin',?,?,?)",
                (member_id, equity_cents, str(note or "")[:200], actor["id"], now))
    audit(con, actor["id"], "equity_changed", f"{m['approved_equity_cents']} -> {equity_cents} cents; {str(note or '')[:200]}",
          user_id=m["user_id"], member_id=member_id, now=now)
    return member_by_id(con, member_id)


# ---------------------------------------------------------------- HTTP helpers
async def _body(request):
    return await auth._json(request)


def _admin_invites(con, request) -> list:
    rows = con.execute("SELECT * FROM ec_invitations ORDER BY id DESC LIMIT 100").fetchall()
    return [invite_public(dict(r), request) for r in rows]


# ---------------------------------------------------------------- public / member API
async def public_view(request):
    with closing(db()) as con:
        m = mode(con)
        out = {"mode": m, "open": m != "off", "tiers": tier_public(),
               "risk_disclosure": next((a for a in current_agreements(con) if a["kind"] == "risk_disclosure"), None)}
    return JSONResponse(out)


async def me_get(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        if not allowed(user, con):
            raise HTTPException(403, "The Executive Club is not open to you yet")
        m = member_by_user(con, user["id"])
        if user.get("tier") == "admin":
            rows = con.execute("SELECT * FROM ec_invitations ORDER BY id DESC LIMIT 50").fetchall()
            ref_rows = con.execute("SELECT * FROM ec_invitations WHERE issuer_id=? AND issuer_type='member' ORDER BY id DESC LIMIT 20",
                                   (user["id"],)).fetchall() if m else []
        else:
            rows = con.execute("SELECT * FROM ec_invitations WHERE issuer_id=? AND issuer_type='member' ORDER BY id DESC LIMIT 20",
                               (user["id"],)).fetchall()
            ref_rows = rows
        return JSONResponse({
            "mode": mode(con), "tiers": tier_public(),
            "member": member_public(con, m) if m else None,
            "agreements": current_agreements(con), "accepted": sorted(accepted_kinds(con, user["id"])),
            "invitations": [invite_public(dict(r), request) for r in rows],
            "referrals": [invite_public(dict(r), request) for r in ref_rows],
            "can_refer": bool(m and is_active(m) and m["tier"]), "referral_max": MEMBER_REFERRALS_MAX,
            "risk_disclosure": next((a for a in current_agreements(con) if a["kind"] == "risk_disclosure"), None)})


async def invite_redeem(request):
    user = auth.require_user(request)
    d = await _body(request)
    now = _now()
    with closing(db()) as con:
        require_allowed(user, con)
        refresh_invitations(con, now)              # keep expired invitations expired even when this request fails
        con.commit()
        m = redeem_invitation(con, user, d.get("code"), now=now)
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def referral_create(request):
    user = auth.require_user(request)
    d = await _body(request)
    with closing(db()) as con:
        require_allowed(user, con)
        inv = create_invitation(con, user, "", d.get("email"), issuer_type="member", note=d.get("note"), now=_now())
        con.commit()
        return JSONResponse({"ok": True, "invitation": invite_public(inv, request)})


async def agreements_get(request):
    user = auth.require_user(request)
    with closing(db()) as con:
        require_allowed(user, con)
        return JSONResponse({"agreements": current_agreements(con), "accepted": sorted(accepted_kinds(con, user["id"]))})


async def agreements_accept(request):
    user = auth.require_user(request)
    d = await _body(request)
    kind = str(d.get("kind") or "").strip()
    with closing(db()) as con:
        require_allowed(user, con)
        a = accept_agreement(con, user, kind, request.client.host if request.client else "")
        con.commit()
        return JSONResponse({"ok": True, "kind": kind, "version": a["version"], "accepted": sorted(accepted_kinds(con, user["id"]))})


# ---------------------------------------------------------------- admin API
async def admin_overview(request):
    auth.require_admin(request)
    with closing(db()) as con:
        refresh_invitations(con)
        con.commit()
        counts = {r["status"]: r["c"] for r in con.execute("SELECT status, COUNT(*) AS c FROM ec_members GROUP BY status").fetchall()}
        inv = {r["status"]: r["c"] for r in con.execute("SELECT status, COUNT(*) AS c FROM ec_invitations GROUP BY status").fetchall()}
        return JSONResponse({"mode": mode(con), "modes": list(MODES), "tiers": tier_public(), "members": counts, "invitations": inv})


async def admin_mode(request):
    u = auth.require_admin(request)
    d = await _body(request)
    if d.get("mode") not in MODES:
        raise HTTPException(422, "Mode must be off, admin, pilot or public")
    with closing(db()) as con:
        _put(con, "mode", d["mode"])
        audit(con, u["id"], "mode_changed", f"mode {d['mode']}")
        con.commit()
    print(f"[execclub] mode set to {d['mode']} by admin {u['id']}", flush=True)
    return JSONResponse({"ok": True, "mode": d["mode"]})


async def admin_invite_create(request):
    u = auth.require_admin(request)
    d = await _body(request)
    with closing(db()) as con:
        inv = create_invitation(con, u, d.get("tier"), d.get("email"), issuer_type="admin",
                                expires_days=d.get("expires_days"), note=d.get("note"), now=_now())
        con.commit()
        return JSONResponse({"ok": True, "invitation": invite_public(inv, request)})


async def admin_invites(request):
    auth.require_admin(request)
    with closing(db()) as con:
        refresh_invitations(con)
        con.commit()
        return JSONResponse({"invitations": _admin_invites(con, request)})


async def admin_invite_revoke(request):
    u = auth.require_admin(request)
    iid = request.path_params["iid"]
    d = await _body(request)
    reason = str(d.get("reason") or "").strip()[:200]
    with closing(db()) as con:
        inv = con.execute("SELECT * FROM ec_invitations WHERE id=?", (iid,)).fetchone()
        if not inv:
            raise HTTPException(404, "Invitation not found")
        cur = con.execute("UPDATE ec_invitations SET status='revoked', revoked_by=?, revoked_at=?, revoked_reason=? "
                          "WHERE id=? AND status='pending'", (u["id"], _now(), reason, iid))
        if cur.rowcount != 1:
            raise HTTPException(409, "Only a pending invitation can be revoked")
        invite_event(con, iid, "revoked", reason, user_id=inv["target_user_id"], actor_id=u["id"])
        audit(con, u["id"], "invitation_revoked", f"invite {iid}: {reason}", user_id=inv["target_user_id"])
        con.commit()
        return JSONResponse({"ok": True})


def _members_list(con) -> list:
    rows = con.execute("SELECT m.*, u.email AS email FROM ec_members m LEFT JOIN users u ON u.id=m.user_id ORDER BY m.id DESC LIMIT 200").fetchall()
    out = []
    for r in rows:
        d = member_public(con, dict(r))
        d["email"] = r["email"]
        out.append(d)
    return out


async def admin_members(request):
    auth.require_admin(request)
    with closing(db()) as con:
        return JSONResponse({"members": _members_list(con), "tiers": tier_public()})


async def admin_approve(request):
    u = auth.require_admin(request)
    mid = request.path_params["mid"]
    d = await _body(request)
    cents = usd_to_cents(d.get("equity_usd"))
    with closing(db()) as con:
        m = approve_application(con, u, mid, cents, tier=d.get("tier"), note=str(d.get("note") or ""))
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def admin_reject(request):
    u = auth.require_admin(request)
    mid, d = request.path_params["mid"], await _body(request)
    with closing(db()) as con:
        m = reject_application(con, u, mid, str(d.get("note") or ""))
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def admin_suspend(request):
    u = auth.require_admin(request)
    mid, d = request.path_params["mid"], await _body(request)
    with closing(db()) as con:
        m = suspend_member(con, u, mid, str(d.get("note") or ""))
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def admin_reactivate(request):
    u = auth.require_admin(request)
    mid, d = request.path_params["mid"], await _body(request)
    with closing(db()) as con:
        m = reactivate_member(con, u, mid, str(d.get("note") or ""))
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def admin_end(request):
    u = auth.require_admin(request)
    mid, d = request.path_params["mid"], await _body(request)
    with closing(db()) as con:
        m = end_member(con, u, mid, str(d.get("note") or ""))
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def admin_equity(request):
    u = auth.require_admin(request)
    mid, d = request.path_params["mid"], await _body(request)
    cents = usd_to_cents(d.get("equity_usd"))
    with closing(db()) as con:
        m = set_equity(con, u, mid, cents, str(d.get("note") or ""))
        con.commit()
        return JSONResponse({"ok": True, "member": member_public(con, m)})


async def admin_fee_offline(request):
    """Record a registration fee received outside the online checkout (for example a bank transfer)."""
    u = auth.require_admin(request)
    mid, d = request.path_params["mid"], await _body(request)
    from . import execclub_billing
    with closing(db()) as con:
        p = execclub_billing.record_fee_offline(con, mid, u, d.get("reference"), d.get("note"))
        con.commit()
        m = member_by_id(con, mid)
        return JSONResponse({"ok": True, "payment": p, "member": member_public(con, m)})


routes = [
    Route("/api/execclub/public", public_view, methods=["GET"]),
    Route("/api/execclub", me_get, methods=["GET"]),
    Route("/api/execclub/redeem", invite_redeem, methods=["POST"]),
    Route("/api/execclub/referrals", referral_create, methods=["POST"]),
    Route("/api/execclub/agreements", agreements_get, methods=["GET"]),
    Route("/api/execclub/agreements/accept", agreements_accept, methods=["POST"]),
    Route("/api/admin/execclub", admin_overview, methods=["GET"]),
    Route("/api/admin/execclub/mode", admin_mode, methods=["POST"]),
    Route("/api/admin/execclub/invitations", admin_invites, methods=["GET"]),
    Route("/api/admin/execclub/invitations", admin_invite_create, methods=["POST"]),
    Route("/api/admin/execclub/invitations/{iid:int}/revoke", admin_invite_revoke, methods=["POST"]),
    Route("/api/admin/execclub/members", admin_members, methods=["GET"]),
    Route("/api/admin/execclub/members/{mid:int}/approve", admin_approve, methods=["POST"]),
    Route("/api/admin/execclub/members/{mid:int}/reject", admin_reject, methods=["POST"]),
    Route("/api/admin/execclub/members/{mid:int}/suspend", admin_suspend, methods=["POST"]),
    Route("/api/admin/execclub/members/{mid:int}/reactivate", admin_reactivate, methods=["POST"]),
    Route("/api/admin/execclub/members/{mid:int}/end", admin_end, methods=["POST"]),
    Route("/api/admin/execclub/members/{mid:int}/equity", admin_equity, methods=["POST"]),
    Route("/api/admin/execclub/members/{mid:int}/fee", admin_fee_offline, methods=["POST"]),
]

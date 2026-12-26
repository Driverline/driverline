-- TradeLens Executive Club (app/execclub*.py). Additive; the app creates these tables itself on first use.
-- Safe to run twice. Back up first. Mirrors app/execclub.py SCHEMA.
CREATE TABLE IF NOT EXISTS ec_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ec_members(id BIGSERIAL PRIMARY KEY, user_id INTEGER UNIQUE NOT NULL, tier TEXT, status TEXT NOT NULL,
    invite_id BIGINT, referred_by INTEGER, approved_equity_cents BIGINT, fee_paid_at BIGINT, fee_expires_at BIGINT,
    approved_by INTEGER, approved_at BIGINT, activated_at BIGINT, suspended_at BIGINT, ended_at BIGINT, status_note TEXT,
    created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ec_members_status ON ec_members(status);
CREATE TABLE IF NOT EXISTS ec_invitations(id BIGSERIAL PRIMARY KEY, code TEXT UNIQUE NOT NULL, issuer_id INTEGER NOT NULL,
    issuer_type TEXT NOT NULL, tier TEXT NOT NULL, target_user_id INTEGER, target_email TEXT, note TEXT,
    status TEXT NOT NULL DEFAULT 'pending', created_at BIGINT NOT NULL, expires_at BIGINT NOT NULL,
    used_by INTEGER, used_at BIGINT, revoked_by INTEGER, revoked_at BIGINT, revoked_reason TEXT, member_id BIGINT);
CREATE INDEX IF NOT EXISTS ix_ec_invitations_status ON ec_invitations(status, expires_at);
CREATE INDEX IF NOT EXISTS ix_ec_invitations_target ON ec_invitations(target_user_id);
CREATE TABLE IF NOT EXISTS ec_invitation_events(id BIGSERIAL PRIMARY KEY, invite_id BIGINT, member_id BIGINT, user_id INTEGER,
    actor_id INTEGER, action TEXT NOT NULL, detail TEXT, created_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS ec_audit(id BIGSERIAL PRIMARY KEY, user_id INTEGER, member_id BIGINT, actor_id INTEGER,
    action TEXT NOT NULL, detail TEXT, created_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS ec_agreements(id BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, version TEXT NOT NULL, title TEXT NOT NULL,
    body TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at BIGINT NOT NULL, UNIQUE(kind, version));
CREATE TABLE IF NOT EXISTS ec_acceptances(id BIGSERIAL PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, version TEXT NOT NULL,
    agreement_id BIGINT, accepted_at BIGINT NOT NULL, ip TEXT, UNIQUE(user_id, kind, version));
CREATE TABLE IF NOT EXISTS ec_equity_events(id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL, account_id BIGINT, kind TEXT NOT NULL,
    approved_equity_cents BIGINT, observed_equity_cents BIGINT, source TEXT, note TEXT, actor_id INTEGER, created_at BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ec_equity_member ON ec_equity_events(member_id, created_at);
CREATE INDEX IF NOT EXISTS ix_ec_equity_account ON ec_equity_events(account_id, created_at);
CREATE TABLE IF NOT EXISTS ec_accounts(id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL, user_id INTEGER NOT NULL,
    ea_account_id BIGINT UNIQUE NOT NULL, login TEXT, server TEXT, currency TEXT, status TEXT NOT NULL DEFAULT 'linked',
    billing_mode TEXT, linked_at BIGINT NOT NULL, linked_by INTEGER, billing_since BIGINT, last_report_at BIGINT, updated_at BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ec_accounts_member ON ec_accounts(member_id);
CREATE TABLE IF NOT EXISTS ec_payments(id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
    product TEXT, order_id BIGINT, ref TEXT, amount_cents BIGINT NOT NULL, method TEXT, period_start BIGINT, period_id BIGINT,
    admin_id INTEGER, created_at BIGINT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_payments_order ON ec_payments(order_id) WHERE order_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_payments_reg ON ec_payments(member_id) WHERE kind = 'registration';
CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_payments_q ON ec_payments(member_id, period_start) WHERE kind = 'quarterly';
CREATE TABLE IF NOT EXISTS ec_service_periods(id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL, user_id INTEGER NOT NULL,
    account_id BIGINT, kind TEXT NOT NULL, starts_at BIGINT NOT NULL, ends_at BIGINT NOT NULL, fee_cents BIGINT NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active', order_id BIGINT, created_at BIGINT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_service_periods ON ec_service_periods(member_id, kind, starts_at);
CREATE TABLE IF NOT EXISTS ec_ps_ledger(id BIGSERIAL PRIMARY KEY, account_id BIGINT NOT NULL, member_id BIGINT NOT NULL,
    deal_id TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT, profit_cents BIGINT NOT NULL DEFAULT 0,
    commission_cents BIGINT NOT NULL DEFAULT 0, swap_cents BIGINT NOT NULL DEFAULT 0, net_cents BIGINT NOT NULL,
    closed_at BIGINT, note TEXT, admin_id INTEGER, created_at BIGINT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_ps_ledger_deal ON ec_ps_ledger(account_id, deal_id);
CREATE INDEX IF NOT EXISTS ix_ec_ps_ledger_acct ON ec_ps_ledger(account_id, closed_at);
CREATE TABLE IF NOT EXISTS ec_highwater(account_id INTEGER PRIMARY KEY, member_id BIGINT NOT NULL, hwm_cents BIGINT NOT NULL DEFAULT 0,
    updated_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS ec_ps_periods(id BIGSERIAL PRIMARY KEY, account_id BIGINT NOT NULL, member_id BIGINT NOT NULL,
    starts_at BIGINT NOT NULL, ends_at BIGINT NOT NULL, status TEXT NOT NULL DEFAULT 'open', start_equity_cents BIGINT,
    realized_net_cents BIGINT, eligible_profit_cents BIGINT, firm_share_cents BIGINT, member_share_cents BIGINT,
    hwm_start_cents BIGINT, hwm_end_cents BIGINT, firm_pct DOUBLE PRECISION, member_pct DOUBLE PRECISION,
    settled_at BIGINT, settled_by INTEGER, reference TEXT, note TEXT, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ec_ps_periods ON ec_ps_periods(account_id, starts_at);
CREATE INDEX IF NOT EXISTS ix_ec_ps_periods_status ON ec_ps_periods(status, ends_at);
CREATE TABLE IF NOT EXISTS ec_events(id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'event',
    description TEXT, location TEXT, starts_at BIGINT, ends_at BIGINT, capacity INTEGER, min_tier TEXT,
    status TEXT NOT NULL DEFAULT 'draft', created_by INTEGER, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS ec_event_applications(id BIGSERIAL PRIMARY KEY, event_id BIGINT NOT NULL, member_id BIGINT NOT NULL,
    user_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'applied', note TEXT, decided_by INTEGER, created_at BIGINT NOT NULL,
    decided_at BIGINT, UNIQUE(event_id, user_id));
CREATE TABLE IF NOT EXISTS ec_rofr_offers(id BIGSERIAL PRIMARY KEY, member_id BIGINT, user_id INTEGER, title TEXT NOT NULL, detail TEXT,
    min_tier TEXT, status TEXT NOT NULL DEFAULT 'open', admin_id INTEGER, note TEXT, created_at BIGINT NOT NULL,
    decided_at BIGINT, closes_at BIGINT);

-- Supabase exposes every public table through its REST API. Row-level security with no policy closes that door;
-- the app reaches the data directly as the table owner, which is not affected. No Executive Club row can be read or changed by a browser.
ALTER TABLE ec_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_invitation_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_agreements ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_acceptances ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_equity_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_service_periods ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_ps_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_highwater ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_ps_periods ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_event_applications ENABLE ROW LEVEL SECURITY;
ALTER TABLE ec_rofr_offers ENABLE ROW LEVEL SECURITY;

-- Rollback (only while the club has no paid members): drop the ec_* tables created above.

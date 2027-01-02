-- TradeLens / Driverline: in-app customer support (Support page for signed-in members). ADDITIVE and safe to run more than once.
-- The app creates it itself (app/app_support.py).
CREATE TABLE IF NOT EXISTS app_support_conversations (user_id BIGINT PRIMARY KEY, profile_name TEXT, email TEXT,
    last_inbound_at BIGINT, last_message_at BIGINT NOT NULL, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS app_support_messages (id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, direction TEXT NOT NULL,
    admin_id INTEGER, body TEXT NOT NULL, status TEXT, error TEXT, created_at BIGINT NOT NULL, read_at BIGINT);
CREATE INDEX IF NOT EXISTS ix_app_support_msg_user ON app_support_messages(user_id, id);
CREATE INDEX IF NOT EXISTS ix_app_support_unread ON app_support_messages(direction, read_at);

-- Supabase exposes every public table through its REST API. Row-level security with no policy closes that door;
-- the app reaches the data directly as the table owner, which is not affected.
ALTER TABLE app_support_conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_support_messages ENABLE ROW LEVEL SECURITY;

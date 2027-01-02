-- TradeLens / Driverline: Telegram customer support (separate support bot, Bot API webhook). ADDITIVE and safe to run more than once.
-- The app creates it itself (app/telegram_support.py).
CREATE TABLE IF NOT EXISTS tg_conversations (tg_chat_id TEXT PRIMARY KEY, profile_name TEXT, username TEXT,
    last_inbound_at BIGINT, last_message_at BIGINT NOT NULL, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS tg_messages (id BIGSERIAL PRIMARY KEY, tg_chat_id TEXT NOT NULL, direction TEXT NOT NULL, tg_message_id BIGINT,
    admin_id INTEGER, body TEXT NOT NULL, status TEXT, error TEXT, created_at BIGINT NOT NULL, read_at BIGINT);
CREATE UNIQUE INDEX IF NOT EXISTS ux_tg_message ON tg_messages(tg_chat_id, tg_message_id);
CREATE INDEX IF NOT EXISTS ix_tg_msg_conv ON tg_messages(tg_chat_id, id);
CREATE INDEX IF NOT EXISTS ix_tg_unread ON tg_messages(direction, read_at);

-- Supabase exposes every public table through its REST API. Row-level security with no policy closes that door;
-- the app reaches the data directly as the table owner, which is not affected.
ALTER TABLE tg_conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE tg_messages ENABLE ROW LEVEL SECURITY;

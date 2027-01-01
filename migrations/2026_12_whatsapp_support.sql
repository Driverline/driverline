-- TradeLens / Driverline: WhatsApp customer support (Meta WhatsApp Business Cloud API). ADDITIVE and safe to run more than once.
-- The app creates it itself (app/whatsapp.py).
CREATE TABLE IF NOT EXISTS wa_conversations (wa_id TEXT PRIMARY KEY, profile_name TEXT, phone_number_id TEXT,
    last_inbound_at BIGINT, last_message_at BIGINT NOT NULL, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS wa_messages (id BIGSERIAL PRIMARY KEY, wa_id TEXT NOT NULL, direction TEXT NOT NULL, wa_message_id TEXT,
    admin_id INTEGER, body TEXT NOT NULL, status TEXT, error TEXT, created_at BIGINT NOT NULL, read_at BIGINT);
CREATE UNIQUE INDEX IF NOT EXISTS ux_wa_message ON wa_messages(wa_message_id);
CREATE INDEX IF NOT EXISTS ix_wa_msg_conv ON wa_messages(wa_id, id);
CREATE INDEX IF NOT EXISTS ix_wa_unread ON wa_messages(direction, read_at);

-- Supabase exposes every public table through its REST API. Row-level security with no policy closes that door;
-- the app reaches the data directly as the table owner, which is not affected.
ALTER TABLE wa_conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE wa_messages ENABLE ROW LEVEL SECURITY;

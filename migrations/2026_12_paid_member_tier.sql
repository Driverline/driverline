-- Paid users become members while their subscription is active, and return to free when it expires.
-- Additive only: the new column defaults to 0 (manually set members and admins are untouched).
ALTER TABLE users ADD COLUMN IF NOT EXISTS paid_tier INTEGER NOT NULL DEFAULT 0;

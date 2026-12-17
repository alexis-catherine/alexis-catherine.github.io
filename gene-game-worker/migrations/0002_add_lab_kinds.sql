-- Adds labs and the species split (Dec 2026) to an existing database.
-- Run once: npx wrangler d1 execute gene-game --remote --file migrations/0002_add_lab_kinds.sql
ALTER TABLE scores ADD COLUMN lab TEXT NOT NULL DEFAULT '';
ALTER TABLE scores ADD COLUMN kinds TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS scores_lab ON scores (lab);

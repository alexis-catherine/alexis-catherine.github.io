-- Adds endless mode to a database created before it existed (Dec 2026).
-- Run once: npx wrangler d1 execute gene-game --remote --file migrations/0001_add_mode.sql
ALTER TABLE scores ADD COLUMN mode TEXT NOT NULL DEFAULT 'timed';

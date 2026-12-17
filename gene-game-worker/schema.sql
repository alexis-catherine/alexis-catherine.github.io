-- Tables for the gene game leaderboard. Safe to run more than once.
CREATE TABLE IF NOT EXISTS scores (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  created TEXT    NOT NULL DEFAULT (datetime('now')),
  name    TEXT    NOT NULL,
  score   INTEGER NOT NULL,
  genes   TEXT    NOT NULL,          -- space-separated HGNC symbols
  hidden  INTEGER NOT NULL DEFAULT 0, -- set to 1 to hide a junk entry
  mode    TEXT    NOT NULL DEFAULT 'timed', -- 'timed' (one minute) or 'endless'
  lab     TEXT    NOT NULL DEFAULT '',      -- lab the player picked, if any
  kinds   TEXT    NOT NULL DEFAULT ''       -- per gene: species whose symbol was typed, or 'shared'
);
CREATE INDEX IF NOT EXISTS scores_lab ON scores (lab);

-- Recent submissions, for rate limiting. Holds a hash of the visitor's IP,
-- never the IP itself, and rows older than a day are deleted.
CREATE TABLE IF NOT EXISTS hits (
  ip TEXT    NOT NULL,
  at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS hits_at ON hits (at);

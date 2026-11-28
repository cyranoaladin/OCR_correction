CREATE TABLE prepared_roster (
  id INTEGER PRIMARY KEY,
  workspace_id INTEGER NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  namespace TEXT NOT NULL,
  roster_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  year TEXT NOT NULL,
  analysed_at TEXT NOT NULL,
  imported_at TEXT,
  preview_token TEXT,
  command_digest TEXT,
  counts TEXT NOT NULL,
  layout TEXT,
  processed_lines TEXT NOT NULL DEFAULT '[]',
  deferred_lines TEXT NOT NULL DEFAULT '[]',
  UNIQUE(workspace_id,namespace,roster_id,digest,year)
);
CREATE TABLE prepared_roster_confirmation (
  token TEXT PRIMARY KEY,
  roster_id INTEGER NOT NULL REFERENCES prepared_roster(id) ON DELETE CASCADE,
  command_digest TEXT NOT NULL,
  result TEXT NOT NULL
);

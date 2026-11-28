CREATE TABLE prepared_origin (
  id INTEGER PRIMARY KEY,
  assessment_id INTEGER NOT NULL REFERENCES assessment,
  namespace TEXT NOT NULL,
  lot_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  private_name TEXT NOT NULL,
  byte_count INTEGER NOT NULL,
  page_count INTEGER NOT NULL,
  UNIQUE(assessment_id,namespace,lot_id,source_id)
);
CREATE TABLE prepared_copy (
  id INTEGER PRIMARY KEY,
  workspace_id INTEGER NOT NULL REFERENCES workspace,
  assessment_id INTEGER NOT NULL REFERENCES assessment,
  namespace TEXT NOT NULL,
  lot_id TEXT NOT NULL,
  manifest_version INTEGER NOT NULL,
  manifest_digest TEXT NOT NULL,
  external_id TEXT NOT NULL,
  derivative_version INTEGER NOT NULL,
  copy_id INTEGER REFERENCES submission ON DELETE SET NULL,
  source_file_id INTEGER REFERENCES source_file ON DELETE SET NULL,
  validation TEXT NOT NULL,
  decisions TEXT NOT NULL,
  UNIQUE(workspace_id,namespace,lot_id,external_id)
);
CREATE INDEX prepared_copy_lookup ON prepared_copy(copy_id);
CREATE TABLE prepared_page (
  page_id INTEGER PRIMARY KEY REFERENCES source_page ON DELETE CASCADE,
  prepared_copy_id INTEGER NOT NULL REFERENCES prepared_copy ON DELETE CASCADE,
  origin_id INTEGER NOT NULL REFERENCES prepared_origin,
  source_number INTEGER NOT NULL,
  derived_number INTEGER NOT NULL,
  geometry TEXT NOT NULL
);
CREATE INDEX prepared_page_origin ON prepared_page(origin_id);

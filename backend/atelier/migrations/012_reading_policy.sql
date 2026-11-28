CREATE TABLE reading_qualification (
  id INTEGER PRIMARY KEY,
  workspace_id INTEGER NOT NULL REFERENCES workspace,
  assessment_id INTEGER NOT NULL,
  profile TEXT NOT NULL,
  content TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  reported_model TEXT NOT NULL,
  account TEXT,
  fingerprints TEXT NOT NULL,
  evidence_kind TEXT NOT NULL,
  reference TEXT NOT NULL,
  held_out_count INTEGER NOT NULL,
  results TEXT NOT NULL,
  author TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX reading_qualification_workspace ON reading_qualification(workspace_id,profile,id);
CREATE TABLE reading_policy (
  id INTEGER PRIMARY KEY,
  qualification_id INTEGER NOT NULL REFERENCES reading_qualification,
  assessment_id INTEGER NOT NULL REFERENCES assessment,
  assessment_version INTEGER NOT NULL,
  connection_revision TEXT NOT NULL,
  sample_percent INTEGER NOT NULL CHECK(sample_percent BETWEEN 1 AND 100),
  enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
  author TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expired_at TEXT,
  expired_reasons TEXT
);
CREATE INDEX reading_policy_assessment ON reading_policy(assessment_id,id);
CREATE TABLE reading_origin (
  copy_id INTEGER NOT NULL REFERENCES submission ON DELETE CASCADE,
  region_id TEXT NOT NULL,
  job_id INTEGER NOT NULL REFERENCES job ON DELETE CASCADE,
  evidence_hash TEXT NOT NULL,
  PRIMARY KEY(copy_id,region_id)
);

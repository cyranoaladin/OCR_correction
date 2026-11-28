CREATE TABLE pap_document (
  id INTEGER PRIMARY KEY,
  reference TEXT NOT NULL UNIQUE,
  workspace_id INTEGER NOT NULL REFERENCES workspace,
  candidate_id INTEGER REFERENCES student ON DELETE SET NULL,
  student_id INTEGER REFERENCES student ON DELETE CASCADE,
  kind TEXT NOT NULL,
  digest TEXT NOT NULL,
  original BLOB NOT NULL,
  text_draft TEXT NOT NULL,
  name TEXT NOT NULL,
  provenance TEXT NOT NULL,
  document_date TEXT,
  review_date TEXT,
  replaces_id INTEGER REFERENCES pap_document ON DELETE SET NULL,
  version INTEGER NOT NULL DEFAULT 1,
  reading_confirmed INTEGER NOT NULL DEFAULT 0 CHECK(reading_confirmed IN (0, 1)),
  author TEXT,
  reviewed_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX pap_document_student ON pap_document(workspace_id, student_id);
CREATE TABLE pap_page (
  document_id INTEGER NOT NULL REFERENCES pap_document ON DELETE CASCADE,
  number INTEGER NOT NULL,
  jpeg BLOB NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  PRIMARY KEY(document_id, number)
);
CREATE TABLE pap_measure (
  id INTEGER PRIMARY KEY,
  reference TEXT NOT NULL,
  version INTEGER NOT NULL,
  document_id INTEGER NOT NULL REFERENCES pap_document ON DELETE CASCADE,
  data TEXT NOT NULL,
  author TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(reference, version)
);
CREATE INDEX pap_measure_source ON pap_measure(document_id);
CREATE TABLE pap_application (
  id INTEGER PRIMARY KEY,
  assessment_id INTEGER NOT NULL,
  student_id INTEGER NOT NULL,
  version INTEGER NOT NULL,
  data TEXT NOT NULL,
  author TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(assessment_id, student_id) REFERENCES roster ON DELETE CASCADE,
  UNIQUE(assessment_id, student_id, version)
);
CREATE TRIGGER mutation_pap_document_deleted AFTER DELETE ON pap_document
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='pap_document' AND result_id=old.id;
END;
CREATE TRIGGER mutation_pap_measure_deleted AFTER DELETE ON pap_measure
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='pap_measure' AND result_id=old.id;
END;
CREATE TRIGGER mutation_pap_application_deleted AFTER DELETE ON pap_application
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='pap_application' AND result_id=old.id;
END;
CREATE TABLE pap_group_receipt (
  key_hash TEXT NOT NULL REFERENCES mutation_receipt(key_hash) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  application_id INTEGER REFERENCES pap_application ON DELETE SET NULL,
  PRIMARY KEY(key_hash,position)
);

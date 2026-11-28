CREATE TABLE pap_dissociation (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES pap_document ON DELETE CASCADE,
  previous_student_id INTEGER NOT NULL REFERENCES student ON DELETE CASCADE,
  previous_reference TEXT NOT NULL UNIQUE,
  successor_reference TEXT NOT NULL,
  previous_version INTEGER NOT NULL,
  digest TEXT NOT NULL,
  reason TEXT NOT NULL,
  author TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX pap_dissociation_student ON pap_dissociation(previous_student_id);
CREATE TRIGGER mutation_pap_dissociation_deleted AFTER DELETE ON pap_dissociation
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='pap_dissociation' AND result_id=old.id;
END;

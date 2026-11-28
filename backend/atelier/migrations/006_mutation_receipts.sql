CREATE TABLE mutation_receipt(
  key_hash TEXT PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  result_kind TEXT NOT NULL,
  result_id INTEGER
);
CREATE INDEX mutation_receipt_result ON mutation_receipt(result_kind,result_id);
CREATE TRIGGER mutation_copy_deleted AFTER DELETE ON submission
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='copy' AND result_id=old.id;
END;
CREATE TRIGGER mutation_job_deleted AFTER DELETE ON job
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='job' AND result_id=old.id;
END;
CREATE TABLE mutation_batch_item(
  key_hash TEXT NOT NULL REFERENCES mutation_receipt(key_hash) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  object_id INTEGER,
  PRIMARY KEY(key_hash,position)
);
CREATE INDEX mutation_batch_item_target ON mutation_batch_item(object_id);
CREATE TRIGGER mutation_batch_job_deleted AFTER DELETE ON job
BEGIN
  UPDATE mutation_batch_item SET object_id=NULL WHERE object_id=old.id
   AND key_hash IN (SELECT key_hash FROM mutation_receipt WHERE result_kind='batch');
END;
CREATE TRIGGER mutation_batch_copy_deleted AFTER DELETE ON submission
BEGIN
  UPDATE mutation_batch_item SET object_id=NULL WHERE object_id=old.id
   AND key_hash IN (SELECT key_hash FROM mutation_receipt WHERE result_kind='copy_set');
END;
CREATE TRIGGER mutation_assessment_deleted AFTER DELETE ON assessment
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='assessment' AND result_id=old.id;
END;
CREATE TRIGGER mutation_workspace_deleted AFTER DELETE ON workspace
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='workspace' AND result_id=old.id;
END;

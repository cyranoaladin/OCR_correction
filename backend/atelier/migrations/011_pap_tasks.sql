CREATE TABLE pap_task (
  job_id INTEGER PRIMARY KEY REFERENCES job ON DELETE CASCADE,
  reference TEXT NOT NULL UNIQUE,
  workspace_id INTEGER NOT NULL REFERENCES workspace,
  candidate_id INTEGER REFERENCES student ON DELETE SET NULL,
  document_id INTEGER REFERENCES pap_document ON DELETE SET NULL,
  document_reference TEXT,
  document_version INTEGER,
  page_number INTEGER,
  original BLOB,
  input TEXT,
  draft TEXT,
  retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1))
);
CREATE INDEX pap_task_workspace ON pap_task(workspace_id,candidate_id,job_id);
CREATE INDEX pap_task_document ON pap_task(document_id);
CREATE TRIGGER pap_task_cleanup_on_terminal AFTER UPDATE OF state ON job
WHEN new.kind IN ('pap_import','pap_ocr') AND new.state IN ('succeeded','failed','cancelled')
BEGIN
  UPDATE pap_task SET original=NULL,input=NULL WHERE job_id=new.id;
END;
CREATE TRIGGER mutation_pap_task_deleted AFTER DELETE ON pap_task
BEGIN
  UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='pap_task' AND result_id=old.job_id;
END;
CREATE TRIGGER pap_task_retire_document AFTER UPDATE OF document_id ON pap_task
WHEN old.document_id IS NOT NULL AND new.document_id IS NULL
BEGIN
  UPDATE pap_task SET retired=1,draft=NULL WHERE job_id=new.job_id;
END;
CREATE TRIGGER pap_task_retire_after_reassignment AFTER UPDATE OF reference,student_id,candidate_id ON pap_document
WHEN old.reference<>new.reference OR
     coalesce(old.student_id,old.candidate_id,-1) <> coalesce(new.student_id,new.candidate_id,-1)
BEGIN
  UPDATE pap_task SET retired=1,draft=NULL WHERE document_id=new.id;
END;
CREATE TRIGGER pap_task_retire_ocr_after_revision AFTER UPDATE OF version ON pap_document
WHEN old.version<>new.version
BEGIN
  UPDATE pap_task SET retired=1,draft=NULL WHERE document_id=new.id AND document_version IS NOT NULL;
END;

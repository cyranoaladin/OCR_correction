CREATE TABLE reception_review (
  id INTEGER PRIMARY KEY,
  workspace_id INTEGER NOT NULL REFERENCES workspace,
  lot_id TEXT NOT NULL,
  assessment_id INTEGER NOT NULL REFERENCES assessment ON DELETE CASCADE,
  token TEXT NOT NULL,
  expected_count INTEGER NOT NULL CHECK(expected_count BETWEEN 1 AND 100),
  author TEXT NOT NULL,
  created_at TEXT NOT NULL,
  job_id INTEGER REFERENCES job ON DELETE SET NULL,
  retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1))
);
CREATE UNIQUE INDEX reception_open_review ON reception_review(workspace_id,lot_id)
  WHERE job_id IS NULL AND retired=0;
CREATE TABLE reception_review_pick (
  review_id INTEGER NOT NULL REFERENCES reception_review ON DELETE CASCADE,
  copy_external TEXT NOT NULL,
  student_id INTEGER NOT NULL REFERENCES student ON DELETE CASCADE,
  duplicate_reason TEXT NOT NULL,
  position INTEGER NOT NULL,
  PRIMARY KEY(review_id,copy_external),
  UNIQUE(review_id,student_id)
);
CREATE TRIGGER reception_review_retire_after_job_removed
AFTER UPDATE OF job_id ON reception_review
WHEN old.job_id IS NOT NULL AND new.job_id IS NULL
BEGIN
  UPDATE reception_review SET retired=1 WHERE id=old.id;
END;

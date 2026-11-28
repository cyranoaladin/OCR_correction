CREATE TABLE circuit_preparation(
 assessment_id INTEGER PRIMARY KEY REFERENCES assessment(id) ON DELETE CASCADE,
 link_id TEXT NOT NULL UNIQUE,
 instructions TEXT NOT NULL,
 started INTEGER NOT NULL DEFAULT 0 CHECK(started IN (0,1)),
 dossier_sha256 TEXT,
 bareme_sha256 TEXT
);

CREATE TABLE circuit_copy_source(
 assessment_id INTEGER NOT NULL REFERENCES circuit_preparation(assessment_id) ON DELETE CASCADE,
 code TEXT NOT NULL,
 submission_id INTEGER NOT NULL UNIQUE REFERENCES submission(id) ON DELETE CASCADE,
 student_id INTEGER NOT NULL REFERENCES student(id) ON DELETE CASCADE,
 PRIMARY KEY(assessment_id, code)
);

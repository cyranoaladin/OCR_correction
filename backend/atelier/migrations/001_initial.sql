CREATE TABLE workspace(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
INSERT INTO workspace VALUES (1, 'Mon atelier');
CREATE TABLE school_group(
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspace, year TEXT NOT NULL,
 name TEXT NOT NULL, UNIQUE(workspace_id, year, name)
);
CREATE TABLE student(
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspace,
 student_id TEXT NOT NULL, nom TEXT NOT NULL, prenom TEXT NOT NULL,
 UNIQUE(workspace_id, student_id)
);
CREATE TABLE enrollment(
 group_id INTEGER NOT NULL REFERENCES school_group, student_id INTEGER NOT NULL REFERENCES student,
 PRIMARY KEY(group_id, student_id)
);
CREATE TABLE assessment(
 id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES school_group,
 title TEXT NOT NULL, date TEXT NOT NULL, profile TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 variant TEXT NOT NULL DEFAULT 'A', subject TEXT NOT NULL DEFAULT '', reference TEXT NOT NULL DEFAULT '',
 rubric TEXT NOT NULL DEFAULT '[]', rounding TEXT NOT NULL DEFAULT '0.25'
);
CREATE TABLE assessment_revision(
 assessment_id INTEGER NOT NULL REFERENCES assessment, version INTEGER NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(assessment_id, version)
);
CREATE TABLE roster(
 assessment_id INTEGER NOT NULL REFERENCES assessment, student_id INTEGER NOT NULL REFERENCES student,
 identity TEXT NOT NULL, attendance TEXT NOT NULL DEFAULT 'not_imported',
 PRIMARY KEY(assessment_id, student_id)
);
CREATE TABLE source_file(
 id INTEGER PRIMARY KEY, assessment_id INTEGER NOT NULL REFERENCES assessment, kind TEXT NOT NULL,
 name TEXT NOT NULL, digest TEXT NOT NULL, UNIQUE(assessment_id, kind, digest)
);
CREATE TABLE source_page(
 id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES source_file,
 number INTEGER NOT NULL, digest TEXT NOT NULL, thumbnail TEXT, width INTEGER NOT NULL, height INTEGER NOT NULL,
 rotation INTEGER NOT NULL, source_rotation INTEGER NOT NULL DEFAULT 0, blank INTEGER NOT NULL,
 UNIQUE(file_id, number)
);
CREATE INDEX page_digest ON source_page(digest);
CREATE TABLE submission(
 id INTEGER PRIMARY KEY, assessment_id INTEGER NOT NULL REFERENCES assessment, student_id INTEGER REFERENCES student,
 attempt INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
 data TEXT NOT NULL, final_id INTEGER, UNIQUE(assessment_id, student_id, attempt)
);
CREATE TABLE assignment(
 page_id INTEGER PRIMARY KEY REFERENCES source_page, copy_id INTEGER NOT NULL REFERENCES submission,
 position INTEGER NOT NULL, UNIQUE(copy_id, position)
);
CREATE TABLE copy_revision(
 copy_id INTEGER NOT NULL REFERENCES submission, version INTEGER NOT NULL, date TEXT NOT NULL,
 kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(copy_id, version)
);
CREATE TABLE snapshot(
 id INTEGER PRIMARY KEY, copy_id INTEGER NOT NULL REFERENCES submission, created_at TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE job(
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL, target INTEGER, fingerprint TEXT NOT NULL,
 provider TEXT, model TEXT, payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
 priority INTEGER NOT NULL DEFAULT 0, attempt INTEGER NOT NULL DEFAULT 0, lease REAL,
 retry_at REAL NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0,
 estimate INTEGER NOT NULL DEFAULT 0, charged INTEGER NOT NULL DEFAULT 0,
 usage TEXT, result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX job_state ON job(state, priority, id);
CREATE TABLE job_event(
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES job, state TEXT NOT NULL, date TEXT NOT NULL
);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO settings VALUES ('budget', '0');
CREATE TABLE audit(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, entity INTEGER, date TEXT NOT NULL, data TEXT NOT NULL);

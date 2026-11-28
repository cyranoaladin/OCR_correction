CREATE TABLE backup_publication(
    job_id INTEGER PRIMARY KEY REFERENCES job(id) ON DELETE CASCADE,
    stamp TEXT NOT NULL,
    lineage TEXT,
    result TEXT NOT NULL
);

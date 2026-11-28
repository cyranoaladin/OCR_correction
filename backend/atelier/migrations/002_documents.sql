ALTER TABLE source_file ADD COLUMN container_digest TEXT;
ALTER TABLE source_file ADD COLUMN byte_count INTEGER;
ALTER TABLE source_file ADD COLUMN text_draft TEXT NOT NULL DEFAULT '';
ALTER TABLE source_page ADD COLUMN dark_fraction REAL;

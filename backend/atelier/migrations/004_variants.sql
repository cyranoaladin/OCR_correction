CREATE TABLE image_transform(
 id INTEGER PRIMARY KEY, page_id INTEGER NOT NULL REFERENCES source_page,
 digest TEXT NOT NULL, parameters TEXT NOT NULL, geometry TEXT NOT NULL,
 created_at TEXT NOT NULL, UNIQUE(page_id, parameters)
);

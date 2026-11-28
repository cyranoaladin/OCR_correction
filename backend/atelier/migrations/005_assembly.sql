ALTER TABLE assignment ADD COLUMN role TEXT NOT NULL DEFAULT 'answer'
    CHECK (role IN ('answer','continuation','annex','blank'));
ALTER TABLE assignment ADD COLUMN printed_number INTEGER CHECK (printed_number BETWEEN 1 AND 500);
ALTER TABLE assignment ADD COLUMN note TEXT NOT NULL DEFAULT '';
ALTER TABLE roster ADD COLUMN condition_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE roster ADD COLUMN expected_variant TEXT;
ALTER TABLE roster ADD COLUMN accommodations TEXT NOT NULL DEFAULT '[]';

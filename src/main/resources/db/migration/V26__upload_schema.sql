CREATE TABLE upload_schema_entry (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id bigint NOT NULL REFERENCES dataset(id) ON DELETE CASCADE,
    path text NOT NULL,
    location text NOT NULL,
    kind text NOT NULL,
    schema jsonb NOT NULL,
    image_path text,
    needs_review boolean NOT NULL,
    UNIQUE (dataset_id, path, location),
    FOREIGN KEY (dataset_id, image_path) REFERENCES camera_catalog_frame(dataset_id, image_path) ON DELETE CASCADE
);
CREATE INDEX upload_schema_review ON upload_schema_entry(dataset_id, needs_review, id);

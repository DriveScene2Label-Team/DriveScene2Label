ALTER TABLE camera_catalog_frame ADD COLUMN lidar_path text;
CREATE TABLE camera_catalog_embedding (
    frame_id bigint NOT NULL REFERENCES camera_catalog_frame(id) ON DELETE CASCADE,
    model_name text NOT NULL,
    preprocess text NOT NULL,
    embedding vector(768) NOT NULL,
    PRIMARY KEY (frame_id, model_name, preprocess)
);

DROP TRIGGER queue_uploaded_dataset_index ON dataset;
CREATE TRIGGER queue_uploaded_dataset_index AFTER INSERT OR UPDATE OF storage_key ON dataset
    FOR EACH ROW WHEN (NEW.storage_key = 'uploads') EXECUTE FUNCTION queue_uploaded_dataset_index();

INSERT INTO dataset_search_index(dataset_id,status)
SELECT DISTINCT f.dataset_id,'PENDING' FROM camera_catalog_frame f
JOIN dataset d ON d.id=f.dataset_id WHERE d.deletion_requested_at IS NULL
ON CONFLICT DO NOTHING;

ALTER TABLE camera_catalog_frame ADD COLUMN scene_key text GENERATED ALWAYS AS (
    CASE WHEN lidar_path IS NOT NULL THEN regexp_replace(image_path, '/camera/[^/]+/[^/]+$', '')
         WHEN mask_path IS NOT NULL THEN regexp_replace(image_path, '_[0-9]+[.]png$', '')
         ELSE image_path END
) STORED;
CREATE INDEX camera_catalog_scene_frames ON camera_catalog_frame(dataset_id, scene_key, id);
CREATE VIEW camera_catalog_scene AS
    SELECT dataset_id, scene_key, min(id) AS id, count(*) AS frames
    FROM camera_catalog_frame GROUP BY dataset_id, scene_key;

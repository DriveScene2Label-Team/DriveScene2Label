CREATE VIEW camera_catalog_scene_frame AS
    SELECT id,dataset_id,image_path,split,width,height,mask_path,boxes_path,
           CASE WHEN lidar_path IS NULL THEN image_path ELSE scene_key END AS scene_key
    FROM camera_catalog_frame;

CREATE OR REPLACE VIEW camera_catalog_scene AS
    SELECT dataset_id,scene_key,min(id) AS id,count(*) AS frames
    FROM camera_catalog_scene_frame GROUP BY dataset_id,scene_key;

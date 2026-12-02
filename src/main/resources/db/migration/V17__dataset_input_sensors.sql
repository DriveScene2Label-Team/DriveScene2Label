ALTER TABLE dataset ADD COLUMN input_sensor_kind text CHECK (input_sensor_kind IN ('camera','lidar'));

-- The ingest writer records the original sensor arrangement in each converted scene.
-- Keep it after a user removes its last scene and the derived LiDAR_TOP is still present.
UPDATE dataset d SET input_sensor_kind=k.kind
FROM (SELECT dataset_id, CASE min(description) WHEN 'camera_only' THEN 'camera' ELSE 'lidar' END kind
      FROM scene GROUP BY dataset_id
      HAVING bool_and(description IN ('camera_only','lidar_camera')) AND min(description)=max(description)) k
WHERE d.id=k.dataset_id;

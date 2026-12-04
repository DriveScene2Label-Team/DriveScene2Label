package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.service.UploadUsage;
import jakarta.servlet.http.HttpServletRequest;
import java.util.List;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class DatasetLibraryController {
    public record Entry(long id, String name, String version, String sensorKind, long sceneCount,
                        long frameCount, long fileCount, boolean hasCamera, boolean hasRadar,
                        boolean convertedInput, boolean hasLabels, Long sizeBytes, boolean canDelete, String thumbnailUrl) {}

    private final JdbcClient jdbc;
    private final UploadUsage accounts;

    public DatasetLibraryController(JdbcClient jdbc, UploadUsage accounts) {
        this.jdbc = jdbc;
        this.accounts = accounts;
    }

    @GetMapping("/api/datasets/library")
    public List<Entry> library(HttpServletRequest request) {
        return jdbc.sql("""
            SELECT d.id, coalesce(nullif(u.filename,''), CASE WHEN d.storage_key='uploads'
                       THEN 'nuScenes ' || replace(d.version,'v1.0-','') || ' #' || d.id ELSE d.name END) AS name,
                   d.version, coalesce(d.input_sensor_kind, CASE
                     WHEN stats.scenes=0 THEN 'unknown'
                     WHEN EXISTS(SELECT 1 FROM sensor WHERE dataset_id=d.id AND modality='lidar') THEN 'lidar'
                     WHEN EXISTS(SELECT 1 FROM sensor WHERE dataset_id=d.id AND modality='camera') THEN 'camera'
                     ELSE 'unknown' END) AS sensor_kind,
                   stats.scenes AS scene_count, stats.frames+cv.frames AS frame_count,
                   CASE WHEN d.version='inferred-files' THEN (SELECT count(DISTINCT path) FROM upload_schema_entry WHERE dataset_id=d.id)
                        ELSE (SELECT count(*) FROM sample_data WHERE dataset_id=d.id)+cv.files END AS file_count,
                   cv.frames>0 OR EXISTS(SELECT 1 FROM sensor WHERE dataset_id=d.id AND modality='camera') AS has_camera,
                   EXISTS(SELECT 1 FROM sensor WHERE dataset_id=d.id AND modality='radar') AS has_radar,
                   d.input_sensor_kind IS NOT NULL AND cv.frames=0 AS converted_input,
                   cv.labels>0 OR EXISTS(SELECT 1 FROM gt_annotation WHERE dataset_id=d.id)
                     OR EXISTS(SELECT 1 FROM upload_schema_entry WHERE dataset_id=d.id AND image_path IS NOT NULL) AS has_labels,
                   u.size_bytes, d.storage_key='uploads' AND :owner<>'internal'
                       AND (u.owner_id IS NULL OR u.owner_id=:owner) AS can_delete,
                   CASE WHEN cv.first_frame IS NOT NULL THEN '/api/datasets/' || d.id || '/camera-frames/' || cv.first_frame || '/image'
                        ELSE '/api/sensor-files/' || photo.id || '/content' END AS thumbnail_url
            FROM dataset d LEFT JOIN dataset_upload_session u ON d.storage_key='uploads' AND u.id::text=d.root_relative_path
            CROSS JOIN LATERAL (SELECT count(*) scenes, coalesce(sum(nbr_samples),0) frames
                                FROM scene WHERE dataset_id=d.id) stats
            CROSS JOIN LATERAL (SELECT min(id) first_frame,count(*) frames,count(mask_path)+count(boxes_path) labels,
                count(*)+count(mask_path)+count(calibration_path)+count(boxes_path)+count(lidar_path) files FROM camera_catalog_frame WHERE dataset_id=d.id) cv
            LEFT JOIN LATERAL (
                SELECT sd.id FROM (
                    SELECT token FROM scene WHERE dataset_id=d.id ORDER BY name,id LIMIT 1
                ) first_scene
                JOIN sample sm ON sm.dataset_id=d.id AND sm.scene_token=first_scene.token
                JOIN sample_data sd ON sd.dataset_id=d.id AND sd.sample_token=sm.token AND sd.is_key_frame
                JOIN calibrated_sensor cs ON cs.dataset_id=d.id AND cs.token=sd.calibrated_sensor_token
                JOIN sensor sn ON sn.dataset_id=d.id AND sn.token=cs.sensor_token AND sn.modality='camera'
                ORDER BY sm.timestamp_us,sm.id,(sn.channel='CAM_FRONT') DESC,sn.channel,sd.id LIMIT 1
            ) photo ON true
            WHERE d.deletion_requested_at IS NULL
            ORDER BY d.id DESC
            """).param("owner", accounts.owner(request)).query(Entry.class).list();
    }
}

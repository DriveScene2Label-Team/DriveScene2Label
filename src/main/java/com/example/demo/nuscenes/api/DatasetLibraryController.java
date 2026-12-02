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
                        boolean convertedInput, boolean hasLabels, Long sizeBytes, boolean canDelete) {}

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
                   stats.scenes AS scene_count, stats.frames AS frame_count,
                   (SELECT count(*) FROM sample_data WHERE dataset_id=d.id) AS file_count,
                   EXISTS(SELECT 1 FROM sensor WHERE dataset_id=d.id AND modality='camera') AS has_camera,
                   EXISTS(SELECT 1 FROM sensor WHERE dataset_id=d.id AND modality='radar') AS has_radar,
                   d.input_sensor_kind IS NOT NULL AS converted_input,
                   EXISTS(SELECT 1 FROM gt_annotation WHERE dataset_id=d.id) AS has_labels,
                   u.size_bytes, d.storage_key='uploads' AND :owner<>'internal'
                       AND (u.owner_id IS NULL OR u.owner_id=:owner) AS can_delete
            FROM dataset d LEFT JOIN dataset_upload_session u ON d.storage_key='uploads' AND u.id::text=d.root_relative_path
            CROSS JOIN LATERAL (SELECT count(*) scenes, coalesce(sum(nbr_samples),0) frames
                                FROM scene WHERE dataset_id=d.id) stats
            ORDER BY d.id DESC
            """).param("owner", accounts.owner(request)).query(Entry.class).list();
    }
}

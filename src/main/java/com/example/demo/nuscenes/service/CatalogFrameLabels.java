package com.example.demo.nuscenes.service;

import java.util.Optional;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

@Service
public class CatalogFrameLabels {
    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(CatalogFrameLabels.class);
    public record State(long frameId, String status, String errorCode, JsonNode result) {}
    public record Work(long frameId, UUID token, String datasetKey, String imagePath, String lidarPath,
                       int width, int height, String maskPath, String boxesPath) {}
    private final JdbcClient db;
    private final ObjectMapper json;

    public CatalogFrameLabels(JdbcClient db, ObjectMapper json) { this.db = db; this.json = json; }

    public State state(long dataset, long frame, String owner) {
        return db.sql("""
            SELECT f.id, COALESCE(j.status,'IDLE') status, j.error_code, j.result::text AS result
            FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            LEFT JOIN catalog_frame_label j ON j.frame_id=f.id
            JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
            WHERE d.id=:d AND f.id=:f AND d.deletion_requested_at IS NULL
            """).param("d",dataset).param("f",frame).param("owner",owner).query((rs,i) -> {
                var payload = rs.getString("result");
                return new State(rs.getLong("id"),rs.getString("status"),rs.getString("error_code"),
                        payload == null ? null : json.readTree(payload));
            }).optional().orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND,"Frame not found"));
    }

    @Transactional
    public State enqueue(long dataset, long frame, String owner) {
        int changed = db.sql("""
            INSERT INTO catalog_frame_label(frame_id,status)
            SELECT f.id,'PENDING' FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
            WHERE d.id=:d AND f.id=:f AND d.deletion_requested_at IS NULL
            ON CONFLICT(frame_id) DO UPDATE SET status='PENDING',ready_at=now(),error_code=NULL
            WHERE catalog_frame_label.status='FAILED'
            """).param("d",dataset).param("f",frame).param("owner",owner).update();
        var current = state(dataset,frame,owner);
        log.info("[VESPA_FRAME] dataset={} frame={} event={} status={}",dataset,frame,
                changed == 1 ? "queued" : "already_registered",current.status());
        return current;
    }

    public Optional<Work> claim() {
        return db.sql("""
            WITH next AS (
              SELECT j.frame_id, d.root_relative_path, f.image_path, f.lidar_path, f.width, f.height, f.mask_path, f.boxes_path
              FROM catalog_frame_label j JOIN camera_catalog_frame f ON f.id=j.frame_id JOIN dataset d ON d.id=f.dataset_id
              WHERE d.deletion_requested_at IS NULL AND NOT (SELECT maintenance FROM deployment_control WHERE id=1)
                AND ((j.status='PENDING' AND j.ready_at<=now()) OR (j.status='RUNNING' AND j.claimed_at<now()-
                     CASE WHEN f.lidar_path IS NULL THEN interval '10 minutes' ELSE interval '3 hours' END))
              ORDER BY j.ready_at,j.frame_id LIMIT 1 FOR UPDATE OF j SKIP LOCKED
            )
            UPDATE catalog_frame_label j SET status='RUNNING',claimed_at=now(),execution_token=:token
            FROM next WHERE j.frame_id=next.frame_id RETURNING j.frame_id,j.execution_token AS token,
            next.root_relative_path AS dataset_key,next.image_path,next.lidar_path,next.width,next.height,next.mask_path,next.boxes_path
            """).param("token",UUID.randomUUID()).query(Work.class).optional();
    }

    public boolean finish(Work work, String status, JsonNode result, String code) {
        return db.sql("""
            UPDATE catalog_frame_label SET status=:status, result=CAST(:result AS jsonb), error_code=:code,
                execution_token=NULL,ready_at=now()+interval '5 seconds'
            WHERE frame_id=:f AND execution_token=:token AND status='RUNNING'
            """).param("status",status).param("result",result == null ? null : json.writeValueAsString(result))
            .param("code",code).param("f",work.frameId()).param("token",work.token()).update() == 1;
    }
}

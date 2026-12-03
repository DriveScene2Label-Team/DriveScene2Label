package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.api.CodedError;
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
    public record State(long frameId, String status, String errorCode, JsonNode result, Review review) {}
    /** Review of the stored prediction. Labels are identified by their index in {@code result.labels} for this resultKey. */
    public record Review(String resultKey, int version, java.util.List<Deleted> deleted, int staleCount) {}
    public record Deleted(int index, Reason reason) {}
    /** PUT response: the review after saving plus how many changes were applied (0 for an idempotent replay). */
    public record SavedReview(String resultKey, int version, java.util.List<Deleted> deleted, int staleCount, int applied) {}
    public enum Reason { FALSE_POSITIVE, DUPLICATE, WRONG_CLASS, BAD_BOX, OTHER }
    public record ReviewChange(@jakarta.validation.constraints.NotNull @jakarta.validation.constraints.PositiveOrZero Integer index,
                               @jakarta.validation.constraints.NotNull Boolean deleted, Reason reason) {}
    public record ReviewRequest(@jakarta.validation.constraints.NotBlank String resultKey,
                                @jakarta.validation.constraints.NotNull @jakarta.validation.constraints.PositiveOrZero Integer expectedVersion,
                                @jakarta.validation.constraints.NotNull @jakarta.validation.constraints.Size(max=1000)
                                java.util.List<@jakarta.validation.constraints.NotNull @jakarta.validation.Valid ReviewChange> changes) {}
    public record Work(long frameId, UUID token, String datasetKey, String imagePath, String lidarPath,
                       int width, int height, String maskPath, String boxesPath, String calibrationPath) {}
    public record SceneState(int total, int completed, int pending, int running, int failed) {}
    public record PhotoStatus(long frameId,String status) {}
    private static final String PHOTO_SCOPE = """
        FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
        JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
        LEFT JOIN catalog_frame_label j ON j.frame_id=f.id
        WHERE d.id=:d AND f.id IN (:frames) AND f.lidar_path IS NULL AND d.deletion_requested_at IS NULL
        """;
    public java.util.List<PhotoStatus> photoStatus(long dataset,java.util.List<Long> frames,String owner) {
        var rows=db.sql("SELECT f.id AS frame_id, COALESCE(j.status,'IDLE') AS status "+PHOTO_SCOPE+" ORDER BY f.id")
            .param("d",dataset).param("owner",owner).param("frames",frames).query(PhotoStatus.class).list();
        if(rows.size()!=frames.stream().distinct().count()) throw new ResponseStatusException(HttpStatus.NOT_FOUND,"Photo selection unavailable");
        return rows;
    }

    @Transactional
    public java.util.List<PhotoStatus> enqueuePhotos(long dataset,java.util.List<Long> frames,String owner) {
        photoStatus(dataset,frames,owner);
        db.sql("INSERT INTO catalog_frame_label(frame_id,status) SELECT f.id,'PENDING' "+PHOTO_SCOPE+" ORDER BY f.id "+QUEUE_CONFLICT)
            .param("d",dataset).param("owner",owner).param("frames",frames).update();
        var states=photoStatus(dataset,frames,owner);
        log.info("[VESPA_PHOTOS] dataset={} selected={}",dataset,states.size());
        return states;
    }
    private static final String OWNED_SCENE = """
        FROM camera_catalog_scene s JOIN dataset d ON d.id=s.dataset_id
        JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
        JOIN camera_catalog_scene_frame f ON f.dataset_id=s.dataset_id AND f.scene_key=s.scene_key
        """;
    private static final String SCENE_SCOPE = " WHERE d.id=:d AND s.id=:s AND d.deletion_requested_at IS NULL ";
    private static final String QUEUE_CONFLICT = """
        ON CONFLICT(frame_id) DO UPDATE SET status='PENDING',ready_at=now(),error_code=NULL
        WHERE catalog_frame_label.status='FAILED' OR (catalog_frame_label.status='COMPLETED'
            AND COALESCE(catalog_frame_label.result->>'geometryVersion','')<>'2')
        """;
    private final JdbcClient db;
    private final ObjectMapper json;

    public CatalogFrameLabels(JdbcClient db, ObjectMapper json) { this.db = db; this.json = json; }

    public State state(long dataset, long frame, String owner) {
        var state = db.sql("""
            SELECT f.id, COALESCE(j.status,'IDLE') status, j.error_code, j.result::text AS result, md5(j.result::text) AS result_key
            FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            LEFT JOIN catalog_frame_label j ON j.frame_id=f.id
            JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
            WHERE d.id=:d AND f.id=:f AND d.deletion_requested_at IS NULL
            """).param("d",dataset).param("f",frame).param("owner",owner).query((rs,i) -> {
                var payload = rs.getString("result");
                return new State(rs.getLong("id"),rs.getString("status"),rs.getString("error_code"),
                        payload == null ? null : json.readTree(payload),
                        payload == null ? null : new Review(rs.getString("result_key"),0,java.util.List.of(),0));
            }).optional().orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND,"Frame not found"));
        return state.review() == null ? state
            : new State(state.frameId(),state.status(),state.errorCode(),state.result(),review(frame,state.review().resultKey()));
    }

    /** Review of {@code resultKey}; deletions recorded against an earlier result only count as stale. */
    private Review review(long frame, String resultKey) {
        int version = db.sql("SELECT version FROM catalog_frame_label_review WHERE frame_id=:f").param("f",frame)
            .query(Integer.class).optional().orElse(0);
        var deleted = db.sql("""
            SELECT label_index AS index, reason FROM catalog_frame_label_deletion
            WHERE frame_id=:f AND result_key=:k ORDER BY label_index
            """).param("f",frame).param("k",resultKey).query(Deleted.class).list();
        int stale = db.sql("SELECT count(*) FROM catalog_frame_label_deletion WHERE frame_id=:f AND result_key<>:k")
            .param("f",frame).param("k",resultKey).query(Integer.class).single();
        return new Review(resultKey,version,deleted,stale);
    }

    /**
     * Applies pending deletions/restorations in one transaction. The original {@code result} is never modified.
     * A replay whose changes already match the stored state succeeds with {@code applied=0}, even after the version moved on.
     */
    @Transactional
    public SavedReview review(long dataset, long frame, String owner, ReviewRequest request) {
        boolean owned = db.sql("""
            SELECT EXISTS(SELECT 1 FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
            WHERE d.id=:d AND f.id=:f AND d.deletion_requested_at IS NULL)
            """).param("d",dataset).param("f",frame).param("owner",owner).query(Boolean.class).single();
        if (!owned) throw new ResponseStatusException(HttpStatus.NOT_FOUND,"Frame not found");
        record Label(String status, String resultKey, int count) {}
        var label = db.sql("""
            SELECT status, md5(result::text) AS result_key,
                CASE WHEN jsonb_typeof(result->'labels')='array' THEN jsonb_array_length(result->'labels') ELSE 0 END AS count
            FROM catalog_frame_label WHERE frame_id=:f FOR SHARE
            """).param("f",frame).query(Label.class).optional().orElse(null);
        if (label == null || !"COMPLETED".equals(label.status()) || label.resultKey() == null)
            throw new CodedError(HttpStatus.CONFLICT,"LABEL_NOT_READY","라벨 생성이 끝난 프레임만 검수를 저장할 수 있어요.");
        if (!label.resultKey().equals(request.resultKey()))
            throw new CodedError(HttpStatus.CONFLICT,"RESULT_CHANGED","라벨이 새로 생성되어 이 검수를 적용할 수 없어요.");
        var seen = new java.util.HashSet<Integer>();
        for (var change : request.changes()) {
            if (change.index() >= label.count())
                throw new CodedError(HttpStatus.BAD_REQUEST,"INVALID_LABEL_INDEX","라벨 번호가 결과 범위를 벗어났어요: "+change.index());
            if (!seen.add(change.index()))
                throw new CodedError(HttpStatus.BAD_REQUEST,"DUPLICATE_LABEL_INDEX","같은 라벨을 한 번에 두 번 바꿀 수 없어요: "+change.index());
        }
        db.sql("INSERT INTO catalog_frame_label_review(frame_id,result_key) VALUES(:f,:k) ON CONFLICT DO NOTHING")
            .param("f",frame).param("k",label.resultKey()).update();
        int version = db.sql("SELECT version FROM catalog_frame_label_review WHERE frame_id=:f FOR UPDATE")
            .param("f",frame).query(Integer.class).single();
        var current = new java.util.HashSet<Integer>(db.sql(
            "SELECT label_index FROM catalog_frame_label_deletion WHERE frame_id=:f AND result_key=:k")
            .param("f",frame).param("k",label.resultKey()).query(Integer.class).list());
        var effective = request.changes().stream().filter(c -> c.deleted() != current.contains(c.index())).toList();
        if (!effective.isEmpty() && version != request.expectedVersion())
            throw new CodedError(HttpStatus.CONFLICT,"VERSION_CONFLICT","다른 곳에서 먼저 저장했어요. 최신 검수를 불러온 뒤 다시 저장해 주세요.");
        if (!effective.isEmpty()) {
            int next = version + 1;
            for (var change : effective) {
                String reason = change.reason() == null ? null : change.reason().name();
                if (change.deleted()) db.sql("""
                    INSERT INTO catalog_frame_label_deletion(frame_id,result_key,label_index,reason) VALUES(:f,:k,:i,:r)
                    """).param("f",frame).param("k",label.resultKey()).param("i",change.index()).param("r",reason).update();
                else db.sql("DELETE FROM catalog_frame_label_deletion WHERE frame_id=:f AND result_key=:k AND label_index=:i")
                    .param("f",frame).param("k",label.resultKey()).param("i",change.index()).update();
                db.sql("""
                    INSERT INTO catalog_frame_label_review_log(frame_id,result_key,label_index,label_name,action,reason,version,created_by)
                    SELECT :f,:k,:i,COALESCE(result->'labels'->CAST(:i AS int)->>'name',''),:a,:r,:v,:o
                    FROM catalog_frame_label WHERE frame_id=:f
                    """).param("f",frame).param("k",label.resultKey()).param("i",change.index())
                    .param("a",change.deleted() ? "DELETE" : "RESTORE").param("r",change.deleted() ? reason : null)
                    .param("v",next).param("o",owner).update();
            }
            db.sql("UPDATE catalog_frame_label_review SET result_key=:k,version=:v,updated_at=now(),updated_by=:o WHERE frame_id=:f")
                .param("k",label.resultKey()).param("v",next).param("o",owner).param("f",frame).update();
        }
        var saved = review(frame,label.resultKey());
        log.info("[LABEL_REVIEW] dataset={} frame={} applied={} version={}",dataset,frame,effective.size(),saved.version());
        return new SavedReview(saved.resultKey(),saved.version(),saved.deleted(),saved.staleCount(),effective.size());
    }

    /** The stored result with deleted labels removed; boxes3d keeps only the worldBox of the remaining labels. */
    public JsonNode reviewed(long dataset, long frame, String owner) {
        var state = state(dataset,frame,owner);
        if (!"COMPLETED".equals(state.status()) || state.result() == null || !state.result().isObject())
            throw new CodedError(HttpStatus.CONFLICT,"LABEL_NOT_READY","라벨 생성이 끝난 프레임만 검수 결과를 받을 수 있어요.");
        var deleted = new java.util.HashSet<Integer>();
        state.review().deleted().forEach(d -> deleted.add(d.index()));
        var root = (tools.jackson.databind.node.ObjectNode) state.result().deepCopy();
        var labels = json.createArrayNode();
        var worldBoxes = new java.util.ArrayList<JsonNode>();
        int index = 0;
        for (JsonNode label : state.result().path("labels")) {
            if (!deleted.contains(index++)) {
                labels.add(label);
                if (label.has("worldBox")) worldBoxes.add(label.get("worldBox"));
            }
        }
        root.set("labels",labels);
        if (root.has("boxes3d")) {
            var boxes = json.createArrayNode();
            for (JsonNode box : state.result().path("boxes3d")) if (worldBoxes.contains(box)) boxes.add(box);
            root.set("boxes3d",boxes);
        }
        var meta = root.putObject("review");
        meta.put("resultKey",state.review().resultKey());
        meta.put("version",state.review().version());
        var indices = meta.putArray("deletedIndices");
        state.review().deleted().forEach(d -> indices.add(d.index()));
        return root;
    }

    @Transactional
    public State enqueue(long dataset, long frame, String owner) {
        int changed = db.sql("""
            INSERT INTO catalog_frame_label(frame_id,status)
            SELECT f.id,'PENDING' FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            JOIN dataset_upload_session u ON u.id::text=d.root_relative_path AND u.owner_id=:owner
            WHERE d.id=:d AND f.id=:f AND d.deletion_requested_at IS NULL
            """+QUEUE_CONFLICT).param("d",dataset).param("f",frame).param("owner",owner).update();
        var current = state(dataset,frame,owner);
        log.info("[VESPA_FRAME] dataset={} frame={} event={} status={}",dataset,frame,
                changed == 1 ? "queued" : "already_registered",current.status());
        return current;
    }

    public SceneState sceneState(long dataset, long scene, String owner) {
        return db.sql("""
            SELECT count(*) AS total, count(*) FILTER (WHERE j.status='COMPLETED' AND j.result->>'geometryVersion'='2') AS completed,
                count(*) FILTER (WHERE j.status='PENDING') AS pending, count(*) FILTER (WHERE j.status='RUNNING') AS running,
                count(*) FILTER (WHERE j.status='FAILED') AS failed
            """+OWNED_SCENE+" LEFT JOIN catalog_frame_label j ON j.frame_id=f.id "+SCENE_SCOPE+" GROUP BY s.id")
            .param("d",dataset).param("s",scene).param("owner",owner).query(SceneState.class).optional()
            .orElseThrow(()->new ResponseStatusException(HttpStatus.NOT_FOUND,"Scene not found"));
    }

    @Transactional
    public SceneState enqueueScene(long dataset, long scene, String owner) {
        int queued=db.sql("INSERT INTO catalog_frame_label(frame_id,status) SELECT f.id,'PENDING' "+OWNED_SCENE+
            SCENE_SCOPE+" ORDER BY f.id "+QUEUE_CONFLICT).param("d",dataset).param("s",scene).param("owner",owner).update();
        log.info("[VESPA_NATIVE_SCENE] dataset={} scene={} queued={}",dataset,scene,queued);
        return sceneState(dataset,scene,owner);
    }

    public Optional<Work> claim() {
        return db.sql("""
            WITH next AS (
              SELECT j.frame_id, d.root_relative_path, f.image_path, f.lidar_path, f.width, f.height, f.mask_path, f.boxes_path, f.calibration_path
              FROM catalog_frame_label j JOIN camera_catalog_frame f ON f.id=j.frame_id JOIN dataset d ON d.id=f.dataset_id
              WHERE d.deletion_requested_at IS NULL AND NOT (SELECT maintenance FROM deployment_control WHERE id=1)
                AND ((j.status='PENDING' AND j.ready_at<=now()) OR (j.status='RUNNING' AND j.claimed_at<now()-
                     CASE WHEN f.lidar_path IS NULL THEN interval '10 minutes' ELSE interval '3 hours' END))
              ORDER BY j.ready_at,j.frame_id LIMIT 1 FOR UPDATE OF j SKIP LOCKED
            )
            UPDATE catalog_frame_label j SET status='RUNNING',claimed_at=now(),execution_token=:token
            FROM next WHERE j.frame_id=next.frame_id RETURNING j.frame_id,j.execution_token AS token,
            next.root_relative_path AS dataset_key,next.image_path,next.lidar_path,next.width,next.height,next.mask_path,next.boxes_path,next.calibration_path
            """).param("token",UUID.randomUUID()).query(Work.class).optional();
    }

    public boolean finish(Work work, String status, JsonNode result, String code) {
        return db.sql("""
            UPDATE catalog_frame_label SET status=:status, result=COALESCE(CAST(:result AS jsonb),result), error_code=:code,
                execution_token=NULL,ready_at=now()+interval '5 seconds'
            WHERE frame_id=:f AND execution_token=:token AND status='RUNNING'
            """).param("status",status).param("result",result == null ? null : json.writeValueAsString(result))
            .param("code",code).param("f",work.frameId()).param("token",work.token()).update() == 1;
    }
}

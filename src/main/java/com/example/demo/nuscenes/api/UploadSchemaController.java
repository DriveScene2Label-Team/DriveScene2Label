package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.service.UploadUsage;
import com.example.demo.nuscenes.storage.DatasetStorage;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.util.List;
import org.springframework.core.io.FileSystemResource;
import org.springframework.http.*;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

@RestController
@RequestMapping("/api/datasets/{dataset}/schema")
public class UploadSchemaController {
    record Entry(long id, String path, String location, String kind, JsonNode schema, String image, boolean review) {}
    record Page(List<Entry> entries, long total, long pending, boolean canReview) {}
    record Photo(long id, String path) {}
    record Decision(String image) {}
    private static final String ACTIVE = "d.deletion_requested_at IS NULL AND d.version='inferred-files'";
    private final JdbcClient db;
    private final ObjectMapper json;
    private final UploadUsage usage;
    private final DatasetStorage storage;

    public UploadSchemaController(JdbcClient db, ObjectMapper json, UploadUsage usage, DatasetStorage storage) {
        this.db = db; this.json = json; this.usage = usage; this.storage = storage;
    }

    @GetMapping
    public Page list(@PathVariable long dataset, @RequestParam(defaultValue="0") int offset,
                     @RequestParam(defaultValue="true") boolean review, @RequestParam(required=false) Long frame,
                     HttpServletRequest request) {
        if (offset < 0) throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        var filter = " FROM upload_schema_entry e JOIN dataset d ON d.id=e.dataset_id WHERE d.id=:d AND " + ACTIVE
            + (review ? " AND e.needs_review" : "")
            + (frame == null ? "" : " AND e.image_path=(SELECT image_path FROM camera_catalog_frame WHERE dataset_id=:d AND id=:f)");
        var entries = db.sql("SELECT e.*" + filter + " ORDER BY e.id LIMIT 25 OFFSET :o")
            .param("d", dataset).param("f", frame).param("o", offset)
            .query((rs, index) -> new Entry(rs.getLong("id"),rs.getString("path"),rs.getString("location"),
                rs.getString("kind"),json.readTree(rs.getString("schema")),rs.getString("image_path"),rs.getBoolean("needs_review"))).list();
        long total = db.sql("SELECT count(*)" + filter).param("d",dataset).param("f",frame).query(Long.class).single();
        long pending = db.sql("SELECT count(*) FROM upload_schema_entry e JOIN dataset d ON d.id=e.dataset_id WHERE d.id=:d AND e.needs_review AND " + ACTIVE)
            .param("d", dataset).query(Long.class).single();
        boolean canReview = db.sql("""
            SELECT EXISTS(SELECT 1 FROM dataset d JOIN dataset_upload_session u ON u.id::text=d.root_relative_path
            WHERE d.id=:d AND u.owner_id=:owner AND
            """ + ACTIVE + ")").param("d",dataset).param("owner",usage.owner(request)).query(Boolean.class).single();
        return new Page(entries, total, pending, canReview);
    }

    @GetMapping("/photos")
    public List<Photo> photos(@PathVariable long dataset, @RequestParam(defaultValue="") String q) {
        if (q.length() > 512) throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        return db.sql("""
            SELECT f.id,f.image_path AS path FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            WHERE d.id=:d AND strpos(lower(f.image_path),lower(:q))>0 AND
            """ + ACTIVE + " ORDER BY f.id LIMIT 50").param("d", dataset).param("q", q).query(Photo.class).list();
    }

    @PutMapping("/{entry}")
    @ResponseStatus(HttpStatus.NO_CONTENT)
    public void confirm(@PathVariable long dataset, @PathVariable long entry, @RequestBody Decision decision,
                        HttpServletRequest request) {
        int updated = db.sql("""
            UPDATE upload_schema_entry e SET image_path=:image,needs_review=false
            FROM dataset d JOIN dataset_upload_session u ON u.id::text=d.root_relative_path
            WHERE e.id=:e AND e.dataset_id=d.id AND d.id=:d AND e.needs_review AND u.owner_id=:owner
            AND (CAST(:image AS text) IS NULL OR EXISTS(SELECT 1 FROM camera_catalog_frame f WHERE f.dataset_id=d.id AND f.image_path=:image))
            AND
            """ + ACTIVE).param("image",decision.image()).param("d",dataset).param("e",entry)
            .param("owner",usage.owner(request)).update();
        if (updated != 1) throw new ResponseStatusException(HttpStatus.CONFLICT,"항목을 다시 불러오거나 등록된 사진을 선택해 주세요.");
    }

    @GetMapping("/{entry}/source")
    public ResponseEntity<FileSystemResource> source(@PathVariable long dataset, @PathVariable long entry) throws IOException {
        record Source(String root, String path) {}
        var file = db.sql("""
            SELECT d.root_relative_path AS root,e.path FROM upload_schema_entry e JOIN dataset d ON d.id=e.dataset_id
            WHERE d.id=:d AND e.id=:e AND
            """ + ACTIVE).param("d",dataset).param("e",entry).query(Source.class).optional()
            .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND));
        var path = storage.files("uploads", file.root()).resolve(file.path());
        return ResponseEntity.ok().contentType(MediaType.APPLICATION_OCTET_STREAM)
            .header("X-Content-Type-Options","nosniff")
            .header(HttpHeaders.CONTENT_DISPOSITION, ContentDisposition.attachment().filename(path.getFileName().toString(),
                java.nio.charset.StandardCharsets.UTF_8).build().toString()).body(new FileSystemResource(path));
    }
}

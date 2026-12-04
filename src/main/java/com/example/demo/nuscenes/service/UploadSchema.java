package com.example.demo.nuscenes.service;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

/** Catalogs unfamiliar inputs without treating unknown label coordinates as ground truth. */
@Service
public class UploadSchema {
    public static final String VERSION = "inferred-files";
    private static final long MAX_PROFILE_BYTES = 2_000_000;
    private static final int MAX_ROWS = 10_000;
    private final CameraCatalogImport cameras;
    private final JdbcTemplate jdbc;
    private final ObjectMapper json;

    public UploadSchema(CameraCatalogImport cameras, JdbcTemplate jdbc, ObjectMapper json) {
        this.cameras = cameras;
        this.jdbc = jdbc;
        this.json = json;
    }

    record Entry(String path, String location, String kind, Map<String, ?> schema, String image, boolean review) {}
    record Profile(List<CameraCatalogImport.Frame> frames, List<Entry> entries) {}

    Profile inspect(Path root) throws IOException {
        var frames = new ArrayList<CameraCatalogImport.Frame>();
        var entries = new ArrayList<Entry>();
        List<Path> files;
        try (var walk = Files.walk(root)) {
            files = walk.filter(Files::isRegularFile).sorted()
                .filter(path -> !Arrays.asList(relative(root, path).split("/")).contains("__MACOSX"))
                .filter(path -> !path.getFileName().toString().equals(".DS_Store")).toList();
        }
        var byPath = new HashSet<String>();
        int labelRows = 0;
        var byName = new HashMap<String, List<String>>();
        for (Path file : files) {
            String path = relative(root, file);
            if (!path.toLowerCase(Locale.ROOT).matches(".*\\.(png|jpe?g)$")) continue;
            try {
                int[] size = CameraCatalogImport.dimensions(file,
                    Set.of(path.toLowerCase(Locale.ROOT).endsWith(".png") ? "png" : "jpeg"));
                frames.add(new CameraCatalogImport.Frame("upload", path, null, null, null, null, size[0], size[1]));
                entries.add(new Entry(path, "", "image", Map.of("width", size[0], "height", size[1]), null, false));
                byPath.add(path);
                byName.computeIfAbsent(name(path), ignored -> new ArrayList<>()).add(path);
            } catch (IOException | org.springframework.web.server.ResponseStatusException invalid) {
                // An unreadable image remains available in the source archive for review.
            }
        }
        for (Path file : files) {
            String path = relative(root, file);
            if (byPath.contains(path)) continue;
            long size = Files.size(file);
            var schema = new LinkedHashMap<String, Object>();
            schema.put("bytes", size);
            String lower = path.toLowerCase(Locale.ROOT);
            if (lower.endsWith(".json") && size <= MAX_PROFILE_BYTES) {
                try {
                    JsonNode value = json.readTree(Files.readAllBytes(file));
                    JsonNode rows = value.isArray() ? value : value.path("annotations");
                    if (!rows.isArray()) rows = value.path("labels");
                    schema.put("type", value.getNodeType().name().toLowerCase(Locale.ROOT));
                    schema.put("fields", fields(rows.isArray() ? rows : value));
                    entries.add(new Entry(path, "", "json", schema, null, false));
                    var imageIds = new HashMap<String, String>();
                    var seen = new HashSet<String>();
                    for (JsonNode image : value.path("images")) {
                        if (!image.hasNonNull("id")) continue;
                        String id = image.path("id").asText();
                        if (seen.add(id)) imageIds.put(id, reference(image));
                        else imageIds.remove(id);
                    }
                    boolean labels = value.path("annotations").isArray() || value.path("labels").isArray();
                    if (value.isArray()) {
                        for (JsonNode row : rows) {
                            if (reference(row) != null || row.has("image_id") || row.has("bbox")) { labels = true; break; }
                        }
                    }
                    if (labels && rows.isArray() && rows.size() <= MAX_ROWS - labelRows && !rows.isEmpty()) {
                        labelRows += rows.size();
                        var groups = new LinkedHashMap<String, Integer>();
                        String defaultReference = reference(value);
                        String sidecar = sameStem(path, byPath);
                        for (int i = 0; i < rows.size(); i++) {
                            var row = rows.get(i);
                            String ref = reference(row);
                            boolean hasId = row.hasNonNull("image_id");
                            String idRef = hasId ? imageIds.get(row.path("image_id").asText()) : null;
                            String image = match(path, ref != null ? ref : hasId ? idRef : defaultReference, byPath, byName);
                            if (hasId && ref != null && !Objects.equals(image, match(path, idRef, byPath, byName))) image = null;
                            if (ref == null && !hasId && defaultReference == null && value.isObject()) image = sidecar;
                            if (image == null) entries.add(new Entry(path, "row " + (i + 1), "label", Map.of(), null, true));
                            else groups.merge(image, 1, Integer::sum);
                        }
                        groups.forEach((image, count) -> entries.add(new Entry(path, "image " + image, "label", Map.of("rows", count), image, false)));
                    } else {
                        String ref = reference(value);
                        String image = match(path, ref, byPath, byName);
                        if (ref == null && value.path("shapes").isArray()) image = sameStem(path, byPath);
                        entries.set(entries.size()-1, new Entry(path, "", image == null ? "json" : "label", schema, image, image == null));
                    }
                    continue;
                } catch (tools.jackson.core.JacksonException invalid) {
                    schema.put("issue", "invalid_json");
                }
            }
            if ((lower.endsWith(".csv") || lower.endsWith(".tsv")) && size <= MAX_PROFILE_BYTES) {
                try {
                    var records = readTable(Files.readString(file), lower.endsWith(".tsv") ? '\t' : ',');
                    var columns = columns(records);
                    schema.put("columns", columns);
                    var referenceColumns = List.of("image_path","image","file_name","filename","imagepath");
                    var header = records.isEmpty() ? List.<String>of() : records.getFirst();
                    var candidates = java.util.stream.IntStream.range(0,header.size())
                        .filter(i -> referenceColumns.contains(header.get(i).strip().toLowerCase(Locale.ROOT))).toArray();
                    boolean hasReferences = candidates.length > 0;
                    boolean canMatch = !columns.isEmpty() && candidates.length == 1 && records.size()-1 <= MAX_ROWS-labelRows;
                    entries.add(new Entry(path, "", "table", schema, null, columns.isEmpty() || (hasReferences && !canMatch)));
                    if (canMatch) {
                        labelRows += records.size()-1;
                        for (int i = 1; i < records.size(); i++) {
                            String reference = records.get(i).get(candidates[0]).strip();
                            String image = match(path, reference, byPath, byName);
                            entries.add(new Entry(path, "row " + i, "label", Map.of(), image, image == null));
                        }
                    }
                    continue;
                } catch (java.nio.charset.CharacterCodingException invalid) {
                    schema.put("issue", "invalid_utf8");
                }
            }
            // Common per-image sidecars such as front/001.txt and front/001.jpg.
            String image = lower.endsWith(".txt") ? sameStem(path, byPath) : null;
            entries.add(new Entry(path, "", image == null ? "file" : "label", schema, image, image == null));
        }
        return new Profile(frames, entries);
    }

    private static List<List<String>> readTable(String text, char delimiter) {
        var records = new ArrayList<List<String>>();
        var row = new ArrayList<String>();
        var cell = new StringBuilder();
        boolean quoted = false;
        for (int i = text.startsWith("\uFEFF") ? 1 : 0; i <= text.length() && records.size() <= MAX_ROWS; i++) {
            char ch = i == text.length() ? '\n' : text.charAt(i);
            if (quoted) {
                if (ch == '"' && i+1 < text.length() && text.charAt(i+1) == '"') { cell.append('"'); i++; }
                else if (ch == '"') quoted = false;
                else cell.append(ch);
            } else if (ch == '"' && cell.isEmpty()) quoted = true;
            else if (ch == delimiter || ch == '\r' || ch == '\n') {
                row.add(cell.toString());
                cell.setLength(0);
                if (ch != delimiter) {
                    if (row.size() > 1 || !row.getFirst().isEmpty()) records.add(row);
                    row = new ArrayList<>();
                    if (ch == '\r' && i+1 < text.length() && text.charAt(i+1) == '\n') i++;
                }
            } else cell.append(ch);
            if (row.size() > 100 || cell.length() > 8192) return List.of();
        }
        if (quoted || records.isEmpty()) return List.of();
        if (records.size() > MAX_ROWS && text.lines().count() > MAX_ROWS + 1) return List.of();
        return records;
    }

    private static Map<String, Set<String>> columns(List<List<String>> records) {
        if (records.isEmpty()) return Map.of();
        var header = records.getFirst();
        if (header.stream().anyMatch(String::isBlank) || new HashSet<>(header).size() != header.size()) return Map.of();
        var columns = new LinkedHashMap<String, Set<String>>();
        header.forEach(name -> columns.put(name, new LinkedHashSet<>()));
        int sampled = 0;
        for (var record : records.subList(1, records.size())) {
            if (record.size() != header.size()) return Map.of();
            if (++sampled > 100) continue;
            for (int i = 0; i < record.size(); i++) {
                String value = record.get(i).strip();
                String type = value.isEmpty() ? "empty" : value.matches("(?i)true|false") ? "boolean"
                    : value.matches("[+-]?\\d+") ? "integer"
                    : value.matches("[+-]?(?:\\d+\\.?\\d*|\\.\\d+)(?:[eE][+-]?\\d+)?") ? "number" : "string";
                columns.get(header.get(i)).add(type);
            }
        }
        return columns;
    }

    private static Map<String, Set<String>> fields(JsonNode value) {
        var fields = new LinkedHashMap<String, Set<String>>();
        int sampled = 0;
        for (JsonNode row : value.isArray() ? value : List.of(value)) {
            if (++sampled > 100) break;
            if (row.isObject()) row.properties().forEach(field -> {
                if (fields.size() < 100 || fields.containsKey(field.getKey()))
                    fields.computeIfAbsent(field.getKey(), ignored -> new LinkedHashSet<>())
                        .add(field.getValue().getNodeType().name().toLowerCase(Locale.ROOT));
            });
        }
        return fields;
    }

    private static String reference(JsonNode row) {
        for (String key : List.of("imagePath", "image_path", "image", "file_name", "filename", "fileName")) {
            if (row.path(key).isTextual()) return row.path(key).asText();
        }
        return null;
    }

    private static String match(String source, String ref, Set<String> paths, Map<String,List<String>> names) {
        if (ref == null || ref.isBlank()) return null;
        String clean = ref.replace('\\', '/');
        while (clean.startsWith("./")) clean = clean.substring(2);
        if (clean.startsWith("/") || clean.contains(":") || Arrays.asList(clean.split("/")).contains("..")) return null;
        String sibling = source.substring(0, source.lastIndexOf('/') + 1) + clean;
        boolean direct = paths.contains(clean), relative = paths.contains(sibling);
        if (direct && relative && !clean.equals(sibling)) return null;
        if (direct || relative) return direct ? clean : sibling;
        var candidates = names.getOrDefault(clean, List.of());
        return candidates.size() == 1 ? candidates.getFirst() : null;
    }

    private static String sameStem(String path, Set<String> paths) {
        var stem = path.substring(0, path.lastIndexOf('.'));
        var matches = List.of(".jpg", ".jpeg", ".png").stream().map(ext -> stem + ext).filter(paths::contains).toList();
        return matches.size() == 1 ? matches.getFirst() : null;
    }

    private static String relative(Path root, Path file) { return root.relativize(file).toString().replace('\\', '/'); }
    private static String name(String path) { return path.substring(path.lastIndexOf('/') + 1); }

    @Transactional
    public DatasetUploadService.Uploaded register(String key, String checksum, Profile profile) {
        var result = cameras.register(key, checksum, profile.frames, VERSION, "camera");
        jdbc.batchUpdate("""
            INSERT INTO upload_schema_entry(dataset_id,path,location,kind,schema,image_path,needs_review)
            VALUES (?,?,?,?,CAST(? AS jsonb),?,?)
            """, profile.entries, 128, (ps, entry) -> {
                ps.setLong(1, result.datasetId());
                ps.setString(2, entry.path);
                ps.setString(3, entry.location);
                ps.setString(4, entry.kind);
                ps.setString(5, json.writeValueAsString(entry.schema));
                ps.setString(6, entry.image);
                ps.setBoolean(7, entry.review);
            });
        return result;
    }
}

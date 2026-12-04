package com.example.demo.nuscenes.service;

import java.io.IOException;
import java.nio.file.*;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.*;
import javax.imageio.ImageIO;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

@Service
public class CameraCatalogImport {
    private static final Set<String> SPLITS = Set.of("train", "val", "test");
    public record Frame(String split, String image, String mask, String calibration, String boxes, String lidar, int width, int height) {}
    private static final java.util.regex.Pattern A2D2 = java.util.regex.Pattern.compile(
        "(?:.*/)?(\\d{8}_\\d{6})/camera/(cam_[^/]+)/(\\d+)_camera_([^/]+)_(\\d+)\\.png");
    private final JdbcTemplate jdbc;
    public CameraCatalogImport(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    public List<Frame> inspect(Path root) throws IOException {
        var images = new ArrayList<Path>();
        var kitti = new ArrayList<Path>();
        var masks = new HashSet<Path>();
        var a2d2 = new ArrayList<Frame>();
        try (var files = Files.walk(root)) {
            for (var file : files.filter(Files::isRegularFile).sorted().toList()) {
                if (!file.getFileName().toString().toLowerCase(Locale.ROOT).endsWith(".png")) continue;
                String dir = file.getParent().getFileName().toString();
                var match = A2D2.matcher(relative(root,file));
                if (match.matches()) {
                    var sequence = file.getParent().getParent().getParent();
                    var base = match.group(3);
                    var suffix = "_" + match.group(4) + "_" + match.group(5);
                    var lidar = sequence.resolve("lidar").resolve(dir).resolve(base+"_lidar"+suffix+".npz");
                    var labels = sequence.resolve("label3D").resolve(dir);
                    var boxes = labels.resolve(base+"_label3D"+suffix+".json");
                    var metadata = file.resolveSibling(base+"_camera"+suffix+".json");
                    if (!Files.isRegularFile(lidar) || !Files.isRegularFile(metadata) || (Files.isDirectory(labels) && !Files.isRegularFile(boxes)))
                        throw invalid("A2D2 프레임과 대응하는 센서 파일을 확인해 주세요: "+file.getFileName());
                    var size=dimensions(file);
                    a2d2.add(new Frame(match.group(1),relative(root,file),null,relative(root,metadata),
                        Files.isRegularFile(boxes)?relative(root,boxes):null,relative(root,lidar),size[0],size[1]));
                }
                if (dir.equals("image_2")) kitti.add(file);
                if (SPLITS.contains(dir)) images.add(file);
                if (dir.endsWith("annot") && SPLITS.contains(dir.substring(0,dir.length()-5))) masks.add(file);
            }
        }
        var frames = new ArrayList<Frame>();
        if (masks.isEmpty()) images.clear();
        if (!a2d2.isEmpty()) {
            if (!kitti.isEmpty() || !images.isEmpty() || !masks.isEmpty()) throw invalid("한 번에 한 데이터셋을 올려 주세요.");
            return a2d2;
        }
        if (!kitti.isEmpty() && (!images.isEmpty() || !masks.isEmpty())) throw invalid("ZIP 한 개에 CamVid와 KITTI를 함께 넣을 수 없습니다.");
        for (var image : kitti) {
            var split = image.getParent().getParent();
            if (Files.exists(split.resolve("velodyne")))
                throw invalid("이 KITTI 경로는 LiDAR가 없는 image_2 + calib 세트를 지원합니다.");
            var name=image.getFileName().toString();
            var calibration=split.resolve("calib").resolve(name.substring(0,name.length()-4)+".txt");
            if (!Files.isRegularFile(calibration)) throw invalid("대응하는 KITTI calib 파일이 없습니다: " + name);
            var labels=split.resolve("label_2");
            var boxes=labels.resolve(calibration.getFileName());
            if(Files.isDirectory(labels) && !Files.isRegularFile(boxes)) throw invalid("대응하는 KITTI label_2 파일이 없습니다: " + name);
            int[] dimensions = dimensions(image);
            frames.add(new Frame(split.getFileName().toString(),relative(root,image),null,relative(root,calibration),
                Files.isRegularFile(boxes)?relative(root,boxes):null,null,dimensions[0],dimensions[1]));
        }
        for (var image : images) {
            String split = image.getParent().getFileName().toString();
            var mask = image.getParent().resolveSibling(split + "annot").resolve(image.getFileName());
            if (!masks.remove(mask)) throw invalid("이미지와 이름이 같은 클래스 ID 마스크가 필요합니다: " + image.getFileName());
            int[] dimensions = dimensions(image);
            int[] maskSize = dimensions(mask);
            if (!Arrays.equals(dimensions, maskSize)) throw invalid("사진과 마스크 크기가 다릅니다: " + image.getFileName());
            var raster = ImageIO.read(mask.toFile()).getRaster();
            if (raster.getNumBands() != 1) throw invalid("마스크는 1채널 클래스 ID PNG여야 합니다.");
            int[] row = new int[dimensions[0]];
            for (int y=0; y<dimensions[1]; y++) {
                raster.getSamples(0,y,row.length,1,0,row);
                for (int id : row) if (id > 11) throw invalid("지원하는 CamVid 클래스 ID는 0~11입니다.");
            }
            frames.add(new Frame(split,relative(root,image),relative(root,mask),null,null,null,dimensions[0],dimensions[1]));
        }
        if (!masks.isEmpty()) throw invalid("대응하는 사진이 없는 CamVid 마스크가 있습니다.");
        return frames;
    }

    private static String relative(Path root,Path file) { return root.relativize(file).toString().replace('\\','/'); }
    private static ResponseStatusException invalid(String reason) { return new ResponseStatusException(HttpStatus.BAD_REQUEST,reason); }
    private static int[] dimensions(Path file) throws IOException {
        return dimensions(file, Set.of("png"));
    }

    static int[] dimensions(Path file, Set<String> formats) throws IOException {
        try (var stream = ImageIO.createImageInputStream(file.toFile())) {
            var readers = ImageIO.getImageReaders(stream);
            if (!readers.hasNext()) throw invalid("PNG를 읽을 수 없습니다: " + file.getFileName());
            var reader = readers.next();
            try {
                if (!formats.contains(reader.getFormatName().toLowerCase(Locale.ROOT))) throw invalid("지원하지 않는 이미지 형식입니다.");
                reader.setInput(stream,true,true);
                int w = reader.getWidth(0), h = reader.getHeight(0);
                if ((long)w*h > 16_000_000 || w>16384 || h>16384) throw invalid("CamVid 이미지 크기가 너무 큽니다.");
                return new int[]{w,h};
            } finally { reader.dispose(); }
        }
    }
    public static String checksum(Path archive) throws IOException {
        try {
            var sha = MessageDigest.getInstance("SHA-256");
            try (var input = new DigestInputStream(Files.newInputStream(archive),sha)) {
                input.transferTo(java.io.OutputStream.nullOutputStream());
            }
            return HexFormat.of().formatHex(sha.digest());
        } catch (NoSuchAlgorithmException error) { throw new IllegalStateException(error); }
    }

    @Transactional
    public DatasetUploadService.Uploaded register(String key,String checksum,List<Frame> frames) {
        boolean hasLidar=frames.getFirst().lidar()!=null;
        String version=hasLidar?"a2d2-front":frames.getFirst().mask()==null?"kitti-object-camera":"camvid-segnet";
        return register(key, checksum, frames, version, hasLidar ? "lidar" : "camera");
    }

    @Transactional
    public DatasetUploadService.Uploaded register(String key, String checksum, List<Frame> frames, String version, String sensor) {
        long dataset = jdbc.queryForObject("""
            INSERT INTO dataset(name,version,storage_key,root_relative_path,source_checksum,input_sensor_kind)
            VALUES(?,?,'uploads',?,?,?) RETURNING id
            """,Long.class,"upload-"+key,version,key,checksum,frames.isEmpty() ? null : sensor);
        jdbc.batchUpdate("""
            INSERT INTO camera_catalog_frame(dataset_id,split,image_path,mask_path,calibration_path,boxes_path,width,height,lidar_path)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,frames,128,(ps,frame)->{
                ps.setLong(1,dataset); ps.setString(2,frame.split()); ps.setString(3,frame.image());
                ps.setString(4,frame.mask()); ps.setString(5,frame.calibration());
                ps.setString(6,frame.boxes()); ps.setInt(7,frame.width()); ps.setInt(8,frame.height());
                ps.setString(9,frame.lidar());
            });
        return new DatasetUploadService.Uploaded(dataset,version,0);
    }
}

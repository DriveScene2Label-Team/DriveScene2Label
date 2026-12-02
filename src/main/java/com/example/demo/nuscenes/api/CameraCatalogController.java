package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.storage.DatasetStorage;
import com.example.demo.nuscenes.client.TextEmbeddingClient;
import com.example.demo.nuscenes.service.EmbeddingValidator;
import org.springframework.beans.factory.annotation.Value;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.List;
import javax.imageio.ImageIO;
import org.springframework.core.io.FileSystemResource;
import org.springframework.http.*;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/datasets/{dataset}/camera-frames")
public class CameraCatalogController {
    public record Frame(long id,String imagePath,String split,int width,int height,boolean hasMask,boolean hasBoxes) {}
    private record Files(String root,String image,String mask,String calibration,String boxes,String lidar) {}
    private static final String FRAME_COLUMNS="f.id,f.image_path,f.split,f.width,f.height,f.mask_path IS NOT NULL AS has_mask,f.boxes_path IS NOT NULL AS has_boxes";
    private final TextEmbeddingClient ai;
    private final String model,preprocess;
    private final JdbcClient jdbc;
    private final DatasetStorage storage;
    // SegNet-Tutorial label_colours; class 11 (unlabelled) is transparent.
    private static final int[] PALETTE = {0xff808080,0xff800000,0xffc0c080,0xff804080,
        0xff3c28de,0xff808000,0xffc08080,0xff404080,0xff400080,0xff404000,0xff0080c0,0};
    public CameraCatalogController(JdbcClient jdbc,DatasetStorage storage,TextEmbeddingClient ai,
        @Value("${embedding.model-name}") String model,@Value("${embedding.preprocess}") String preprocess) {
        this.jdbc=jdbc; this.storage=storage; this.ai=ai; this.model=model; this.preprocess=preprocess;
    }

    @GetMapping
    public List<Frame> frames(@PathVariable long dataset,@RequestParam(defaultValue="0") int offset) {
        if (offset < 0) throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        return jdbc.sql("SELECT "+FRAME_COLUMNS+" "+"""
            FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            WHERE f.dataset_id=:d AND d.deletion_requested_at IS NULL ORDER BY f.id LIMIT 50 OFFSET :offset
            """).param("d",dataset).param("offset",offset).query(Frame.class).list();
    }

    @GetMapping("/search")
    public List<Frame> search(@PathVariable long dataset,@RequestParam String q,@RequestParam(defaultValue="12") int limit) {
        if(q.isBlank() || q.length()>1000 || limit<1 || limit>50) throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        var queryVector=EmbeddingValidator.vector(ai.embed(q.strip()),model,"clip-text-tokenizer");
        return jdbc.sql("SELECT "+FRAME_COLUMNS+" "+"""
            FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id JOIN camera_catalog_embedding e ON e.frame_id=f.id
            WHERE d.id=:d AND d.deletion_requested_at IS NULL AND e.model_name=:m AND e.preprocess=:p
            ORDER BY e.embedding <=> CAST(:v AS vector), f.id LIMIT :limit
            """).param("d",dataset).param("m",model).param("p",preprocess).param("v",queryVector).param("limit",limit).query(Frame.class).list();
    }

    @GetMapping("/{frame}/{kind:image|mask|overlay|calibration|boxes|lidar}")
    public ResponseEntity<?> asset(@PathVariable long dataset,@PathVariable long frame,@PathVariable String kind) throws IOException {
        var files=jdbc.sql("""
            SELECT d.root_relative_path AS root,f.image_path AS image,f.mask_path AS mask,f.calibration_path AS calibration,f.boxes_path AS boxes,f.lidar_path AS lidar
            FROM camera_catalog_frame f JOIN dataset d ON d.id=f.dataset_id
            WHERE d.id=:d AND f.id=:f AND d.deletion_requested_at IS NULL
            """).param("d",dataset).param("f",frame).query(Files.class).optional()
            .orElseThrow(()->new ResponseStatusException(HttpStatus.NOT_FOUND));
        String relative=switch(kind) { case "image" -> files.image(); case "calibration" -> files.calibration(); case "boxes" -> files.boxes(); case "lidar" -> files.lidar(); default -> files.mask(); };
        if(relative==null) throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        var path=storage.files("uploads",files.root()).resolve(relative);
        var type=switch(kind) { case "lidar" -> MediaType.APPLICATION_OCTET_STREAM; case "boxes","calibration" -> relative.endsWith(".json")?MediaType.APPLICATION_JSON:MediaType.TEXT_PLAIN; default -> MediaType.IMAGE_PNG; };
        if(!kind.equals("overlay")) return ResponseEntity.ok().contentType(type)
            .header("X-Content-Type-Options","nosniff").body(new FileSystemResource(path));
        var ids=ImageIO.read(path.toFile()).getRaster();
        var overlay=new BufferedImage(ids.getWidth(),ids.getHeight(),BufferedImage.TYPE_INT_ARGB);
        int[] row = new int[ids.getWidth()];
        for(int y=0;y<ids.getHeight();y++) {
            ids.getSamples(0,y,row.length,1,0,row);
            for(int x=0;x<row.length;x++) row[x]=PALETTE[row[x]];
            overlay.setRGB(0,y,row.length,1,row,0,row.length);
        }
        var out=new ByteArrayOutputStream();
        ImageIO.write(overlay,"PNG",out);
        return ResponseEntity.ok().contentType(MediaType.IMAGE_PNG).body(out.toByteArray());
    }
}

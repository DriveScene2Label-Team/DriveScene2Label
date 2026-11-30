package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.dto.LabelRevisionDtos.*;
import com.example.demo.nuscenes.service.LabelRevisionService;
import jakarta.validation.Valid;
import java.nio.charset.StandardCharsets;
import java.util.List;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/auto-label/jobs/{jobId}/revisions")
public class LabelRevisionController {
 private final LabelRevisionService revisions;
 public LabelRevisionController(LabelRevisionService revisions) { this.revisions=revisions; }

 @GetMapping public RevisionList list(@PathVariable long jobId) { return revisions.list(jobId); }
 @GetMapping("/{version}") public RevisionDetail get(@PathVariable long jobId,@PathVariable int version) { return revisions.get(jobId,version); }
 @PostMapping public ResponseEntity<SavedRevision> save(@PathVariable long jobId,@Valid @RequestBody SaveRequest body) {
  return ResponseEntity.status(HttpStatus.CREATED).body(revisions.save(jobId,body));
 }
 @GetMapping("/{version}/download") public ResponseEntity<byte[]> download(@PathVariable long jobId,@PathVariable int version) {
  byte[] bytes=revisions.download(jobId,version);
  String name=revisions.downloadFilename(jobId,version);
  return ResponseEntity.ok().contentType(MediaType.APPLICATION_JSON).contentLength(bytes.length)
   .header(HttpHeaders.CONTENT_DISPOSITION,ContentDisposition.attachment().filename(name,StandardCharsets.UTF_8).build().toString())
   .header("X-Content-Type-Options","nosniff").body(bytes);
 }
 @PostMapping(value="/{version}/blueprint",consumes=MediaType.APPLICATION_JSON_VALUE,produces=MediaType.APPLICATION_OCTET_STREAM_VALUE)
 public ResponseEntity<byte[]> blueprint(@PathVariable long jobId,@PathVariable int version,@Valid @RequestBody BlueprintRequest body) {
  byte[] bytes=revisions.blueprint(jobId,version,body);
  return ResponseEntity.ok().contentType(MediaType.APPLICATION_OCTET_STREAM).contentLength(bytes.length)
   .header("X-Content-Type-Options","nosniff").body(bytes);
 }
}

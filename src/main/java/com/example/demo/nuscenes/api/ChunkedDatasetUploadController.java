package com.example.demo.nuscenes.api;
import com.example.demo.nuscenes.service.ChunkedDatasetUploadService;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import java.io.IOException;
import java.util.UUID;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api/dataset-uploads/sessions")
public class ChunkedDatasetUploadController {
 public record Create(@NotBlank @Size(max=255) String filename,@Positive long sizeBytes) {}
 public record Metrics(@Min(0) @Max(86400000) long transferMs,@Min(0) @Max(86400000) long processingMs,
   @Min(0) @Max(86400000) long totalMs,@Min(0) @Max(5000000000L) long sentBytes,
   @Min(0) @Max(5000000000L) long resumedBytes,@NotNull @Pattern(regexp="completed|failed") String outcome) {}
 private final ChunkedDatasetUploadService service;
 private final com.example.demo.nuscenes.service.UploadUsage accounts;
 private final HttpServletRequest request;
 public ChunkedDatasetUploadController(ChunkedDatasetUploadService service,com.example.demo.nuscenes.service.UploadUsage accounts,HttpServletRequest request) { this.service=service;this.accounts=accounts;this.request=request; }
 private void authorize(UUID id){ accounts.checkSession(id,accounts.owner(request)); }
 @PostMapping @ResponseStatus(HttpStatus.CREATED) public ChunkedDatasetUploadService.Status create(@Valid @RequestBody Create body) throws IOException { return service.create(body.filename(),body.sizeBytes(),accounts.owner(request)); }
 @GetMapping("/{id}") public ChunkedDatasetUploadService.Status status(@PathVariable UUID id) { authorize(id); return service.status(id); }
 @PostMapping("/{id}/resume") public ChunkedDatasetUploadService.Status resume(@PathVariable UUID id) { authorize(id); return service.resume(id); }
 @PostMapping(value="/{id}/parts",consumes=MediaType.APPLICATION_OCTET_STREAM_VALUE)
 public ChunkedDatasetUploadService.Status part(@PathVariable UUID id,@RequestParam long offset,HttpServletRequest request) throws IOException { authorize(id); return service.part(id,offset,request.getInputStream()); }
 @PostMapping("/{id}/complete") @ResponseStatus(HttpStatus.ACCEPTED)
 public ChunkedDatasetUploadService.Status complete(@PathVariable UUID id) { authorize(id); return service.complete(id); }
 /** Optional browser observation, not a billing or correctness signal. No filename, cookie or payload accepted. */
 @PostMapping("/{id}/metrics") @ResponseStatus(HttpStatus.NO_CONTENT)
 public void metrics(@PathVariable UUID id,@Valid @RequestBody Metrics body) {
  authorize(id); var session=service.status(id);
  org.slf4j.LoggerFactory.getLogger(getClass()).info("[UPLOAD_CLIENT] upload={} dataset={} source=browser outcome={} transfer_ms={} processing_ms={} total_ms={} sent_bytes={} resumed_bytes={}",id,session.datasetId(),body.outcome(),body.transferMs(),body.processingMs(),body.totalMs(),body.sentBytes(),body.resumedBytes());
 }
}

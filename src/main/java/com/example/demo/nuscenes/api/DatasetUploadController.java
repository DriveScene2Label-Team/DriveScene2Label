package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.service.DatasetUploadService;
import com.example.demo.nuscenes.storage.DatasetStorage;
import com.example.demo.nuscenes.storage.DatasetArchive;
import java.io.IOException;
import java.nio.file.Files;
import org.springframework.core.io.FileSystemResource;
import org.springframework.http.*;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/dataset-uploads")
public class DatasetUploadController {
 private final DatasetUploadService uploads;
 private final DatasetStorage storage;
 private final JdbcClient jdbc;
 private final com.example.demo.nuscenes.service.UploadUsage accounts;
 public DatasetUploadController(DatasetUploadService uploads,DatasetStorage storage,JdbcClient jdbc,com.example.demo.nuscenes.service.UploadUsage accounts) { this.uploads=uploads;this.storage=storage;this.jdbc=jdbc;this.accounts=accounts; }
 @PostMapping(consumes=MediaType.MULTIPART_FORM_DATA_VALUE)
 @ResponseStatus(HttpStatus.CREATED)
 public DatasetUploadService.Uploaded upload(@RequestParam MultipartFile file,jakarta.servlet.http.HttpServletRequest request) throws IOException {
  if(file.isEmpty() || !DatasetArchive.supported(file.getOriginalFilename()) || file.getOriginalFilename().length()>255)
   throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"올바른 압축 파일을 선택해 주세요.");
  if(file.getSize()>com.example.demo.nuscenes.storage.UploadArchiveStore.MAX_ARCHIVE_BYTES)
   throw new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE,"압축 파일은 5GB 이하만 지원합니다.");
  var id=accounts.reserve(accounts.owner(request),file.getOriginalFilename(),file.getSize(),true);
  try {
   var result=uploads.upload(file,id.toString());
   accounts.finishDirect(id,result.datasetId());
   return result;
  } catch(IOException|RuntimeException error) { accounts.failDirect(id); throw error; }
 }
 @GetMapping("/{datasetId}/original")
 public ResponseEntity<FileSystemResource> original(@PathVariable long datasetId) throws IOException {
  String key=jdbc.sql("SELECT root_relative_path FROM dataset WHERE id=:id AND storage_key='uploads'").param("id",datasetId).query(String.class).optional()
   .orElseThrow(()->new ResponseStatusException(HttpStatus.NOT_FOUND,"업로드 데이터셋을 찾을 수 없습니다."));
  var file=storage.archive(key);
  if(!Files.isRegularFile(file)) throw new ResponseStatusException(HttpStatus.NOT_FOUND,"원본 압축 파일이 없습니다.");
  return ResponseEntity.ok().contentType(MediaType.APPLICATION_OCTET_STREAM).contentLength(Files.size(file))
   .header(HttpHeaders.CONTENT_DISPOSITION,"attachment; filename=\"dataset-"+datasetId+DatasetArchive.detect(file).extension+"\"").header("X-Content-Type-Options","nosniff").body(new FileSystemResource(file));
 }
}

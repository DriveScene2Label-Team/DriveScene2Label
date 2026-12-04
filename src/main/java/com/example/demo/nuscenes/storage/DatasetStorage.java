package com.example.demo.nuscenes.storage;

import java.io.IOException;
import java.nio.file.Path;
import java.nio.file.Files;
import java.util.Comparator;
import java.util.UUID;
import com.example.demo.nuscenes.service.DatasetUploadService;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class DatasetStorage {
 private final DatasetFiles original;
 private final Path uploads;
 private final UploadArchiveStore archives;
 private final long maxExpanded;
 public DatasetStorage(DatasetFiles original,@Value("${uploads.root}") String uploads,UploadArchiveStore archives,
   @Value("${uploads.max-expanded-bytes:8589934592}") long maxExpanded) {
  this.original=original; this.uploads=Path.of(uploads).toAbsolutePath().normalize();
  this.archives=archives;this.maxExpanded=maxExpanded;
 }
 public Path uploads() { return uploads; }
 public synchronized void purgeUpload(UUID upload) throws IOException {
  String key=upload.toString();
  for(var format:DatasetArchive.Format.values()) {
   archives.remove(key,format);
   Files.deleteIfExists(uploads.resolve("archives").resolve(key+format.extension));
  }
  Path cached=uploads.resolve("datasets").resolve(key);
  if(Files.exists(cached)) try(var paths=Files.walk(cached)) {
   for(Path path:paths.sorted(Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
  }
  Files.deleteIfExists(uploads.resolve("incoming").resolve(key+".zip"));
 }
 public DatasetFiles files(String storage,String root) throws IOException {
  if("nuscenes".equals(storage) && ".".equals(root)) return original;
  if("uploads".equals(storage)) {
   validateKey(root);
   Path directory=uploads.resolve("datasets").resolve(root);
   if(!Files.isDirectory(directory)) restore(root,directory);
   return new DatasetFiles(directory.toString());
  }
  throw new IOException("Unsupported dataset storage");
 }
 public static Path metadataRoot(Path root) throws IOException {
  if (Files.isDirectory(root.resolve("v1.0-mini")) || Files.isDirectory(root.resolve("v1.0-trainval"))) return root;
  try(var paths=Files.find(root, 8, (path, attrs) -> attrs.isDirectory()
      && (path.getFileName().toString().equals("v1.0-mini") || path.getFileName().toString().equals("v1.0-trainval"))
      && Files.isRegularFile(path.resolve("scene.json")) && Files.isRegularFile(path.resolve("sample_data.json")))) {
   var parents=paths.map(Path::getParent).distinct().limit(2).toList();
   return parents.size()==1 ? parents.getFirst() : root;
  }
 }
 public synchronized Path archive(String key) throws IOException {
  validateKey(key);
  Path directory=uploads.resolve("archives");
  for(var format:DatasetArchive.Format.values()) {
   Path cached=directory.resolve(key+format.extension);if(Files.isRegularFile(cached)) return cached;
  }
  Files.createDirectories(directory);
  Path partial=directory.resolve(key+"."+UUID.randomUUID()+".part");
  try { archives.fetch(key,partial);return Files.move(partial,directory.resolve(key+DatasetArchive.detect(partial).extension)); }
  finally { Files.deleteIfExists(partial); }
 }
 private synchronized void restore(String key,Path target) throws IOException {
  if(Files.isDirectory(target)) return;
  Files.createDirectories(target.getParent());
  Path staging=Files.createTempDirectory(target.getParent(),".restore-");
  try {
   var log=org.slf4j.LoggerFactory.getLogger(getClass());
   log.info("[CACHE] upload={} event=miss",key);
   long started=System.nanoTime();
   Path source=archive(key);
   log.info("[CACHE] upload={} stage=archive_prepare wall_ms={}",key,(System.nanoTime()-started)/1_000_000);
   started=System.nanoTime();
   DatasetUploadService.extract(source,staging,maxExpanded);
   Files.move(staging,target);
   log.info("[CACHE] upload={} stage=extract event=completed wall_ms={}",key,(System.nanoTime()-started)/1_000_000);
  } finally {
   if(Files.exists(staging)) try(var paths=Files.walk(staging)) { for(Path path:paths.sorted(Comparator.reverseOrder()).toList()) Files.deleteIfExists(path); }
  }
 }
 private void validateKey(String key) throws IOException {
  if(key==null || !key.matches("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")) throw new IOException("Invalid dataset storage key");
 }
}

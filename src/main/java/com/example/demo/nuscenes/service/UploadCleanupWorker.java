package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.storage.DatasetStorage;
import com.example.demo.nuscenes.storage.RecordingFiles;
import java.io.IOException;
import java.util.UUID;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

@Component
@ConditionalOnProperty(name="uploads.worker.enabled",havingValue="true",matchIfMissing=true)
public class UploadCleanupWorker {
 private final JdbcClient jdbc;
 private final DatasetStorage storage;
 private final RecordingFiles recordings;
 private final DatasetDeletion deletion;
 public UploadCleanupWorker(JdbcClient jdbc,DatasetStorage storage,RecordingFiles recordings,DatasetDeletion deletion) {
  this.deletion=deletion;
  this.jdbc=jdbc; this.storage=storage; this.recordings=recordings;
 }
 @Scheduled(fixedDelayString="${uploads.cleanup-interval-ms:30000}",scheduler="cleanupScheduler")
 public boolean purgeDataset() { return deletion.purgeNext(); }
 @Transactional(rollbackFor=Exception.class)
 @Scheduled(fixedDelayString="${uploads.cleanup-interval-ms:30000}",scheduler="cleanupScheduler")
 public boolean purgeRecording() throws IOException {
  var path=jdbc.sql("SELECT relative_path FROM recording_archive_cleanup ORDER BY relative_path LIMIT 1 FOR UPDATE SKIP LOCKED")
      .query(String.class).optional();
  if(path.isPresent()) {
   recordings.purge(path.get());
   jdbc.sql("DELETE FROM recording_archive_cleanup WHERE relative_path=:path").param("path",path.get()).update();
  }
  return path.isPresent();
 }
 @Transactional(rollbackFor=Exception.class)
 @Scheduled(fixedDelayString="${uploads.cleanup-interval-ms:30000}",scheduler="cleanupScheduler")
 public boolean purge() throws IOException {
  var pending=jdbc.sql("SELECT upload_id FROM upload_archive_cleanup ORDER BY upload_id LIMIT 1 FOR UPDATE SKIP LOCKED")
      .query(UUID.class).optional();
  if(pending.isEmpty()) return false;
  storage.purgeUpload(pending.get());
  jdbc.sql("DELETE FROM upload_archive_cleanup WHERE upload_id=:id").param("id",pending.get()).update();
  return true;
 }
}

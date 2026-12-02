package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.storage.DatasetStorage;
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
 public UploadCleanupWorker(JdbcClient jdbc,DatasetStorage storage) { this.jdbc=jdbc; this.storage=storage; }
 @Transactional(rollbackFor=Exception.class)
 @Scheduled(fixedDelayString="${uploads.cleanup-interval-ms:30000}")
 public void purge() throws IOException {
  var pending=jdbc.sql("SELECT upload_id FROM upload_archive_cleanup ORDER BY upload_id LIMIT 1 FOR UPDATE SKIP LOCKED")
      .query(UUID.class).optional();
  if(pending.isEmpty()) return;
  storage.purgeUpload(pending.get());
  jdbc.sql("DELETE FROM upload_archive_cleanup WHERE upload_id=:id").param("id",pending.get()).update();
 }
}

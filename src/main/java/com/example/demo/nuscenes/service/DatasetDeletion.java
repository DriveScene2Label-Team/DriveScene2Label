package com.example.demo.nuscenes.service;

import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

@Service
public class DatasetDeletion {
 private final JdbcClient jdbc;
 public DatasetDeletion(JdbcClient jdbc) { this.jdbc=jdbc; }
 private record Dataset(String storageKey,String rootRelativePath) {}

 private UUID requireOwner(long datasetId,String owner) {
  var dataset=jdbc.sql("SELECT storage_key,root_relative_path FROM dataset WHERE id=:id FOR UPDATE")
      .param("id",datasetId).query(Dataset.class).optional().orElseThrow(DatasetDeletion::missing);
  if(!"uploads".equals(dataset.storageKey()) || owner.equals("internal"))
   throw new ResponseStatusException(HttpStatus.FORBIDDEN,"로그인한 계정으로 업로드 데이터만 삭제할 수 있습니다.");
  var key=UUID.fromString(dataset.rootRelativePath());
  var uploader=jdbc.sql("SELECT owner_id FROM dataset_upload_session WHERE id=:id AND owner_id IS NOT NULL")
      .param("id",key).query(String.class).optional();
  // Legacy uploads have no owner and belong to the existing shared team library.
  if(uploader.isPresent() && !owner.equals(uploader.get()))
   throw new ResponseStatusException(HttpStatus.FORBIDDEN,"이 데이터를 업로드한 계정에서 삭제할 수 있습니다.");
  return key;
 }

 @Transactional
 public void requestRemoval(long datasetId,String owner) {
  try { requireOwner(datasetId,owner); }
  catch(ResponseStatusException error) {
   if(error.getStatusCode().equals(HttpStatus.NOT_FOUND)) return;
   throw error;
  }
  jdbc.sql("UPDATE dataset SET deletion_requested_at=now() WHERE id=:d AND deletion_requested_at IS NULL")
      .param("d",datasetId).update();
 }

 // Keep accepting other removals while a dataset still owns a live GPU or upload job.
 @Transactional
 public boolean purgeNext() {
  var next=jdbc.sql("""
   SELECT d.id,d.root_relative_path FROM dataset d WHERE d.deletion_requested_at IS NOT NULL
    AND NOT EXISTS(SELECT 1 FROM auto_label_job WHERE dataset_id=d.id AND status IN ('PENDING','RUNNING'))
    AND NOT EXISTS(SELECT 1 FROM scene_recording WHERE dataset_id=d.id AND status IN ('PENDING','RUNNING'))
    AND NOT EXISTS(SELECT 1 FROM dataset_search_index WHERE dataset_id=d.id AND status='RUNNING'
      AND updated_at>now()-interval '10 minutes')
    AND NOT EXISTS(SELECT 1 FROM dataset_upload_session WHERE id::text=d.root_relative_path AND status IN ('QUEUED','PROCESSING'))
   ORDER BY d.deletion_requested_at,d.id LIMIT 1 FOR UPDATE OF d SKIP LOCKED
   """).query((rs,n)->new java.util.AbstractMap.SimpleEntry<>(rs.getLong(1),UUID.fromString(rs.getString(2)))).optional();
  next.ifPresent(row->purgeDataset(row.getKey(),row.getValue()));
  return next.isPresent();
 }

 @Transactional
 public void delete(long datasetId, Long sceneId, String owner) {
  var key=requireOwner(datasetId,owner);
  String scene=sceneId==null ? null : jdbc.sql("SELECT token FROM scene WHERE dataset_id=:d AND id=:s FOR UPDATE")
      .param("d",datasetId).param("s",sceneId).query(String.class).optional().orElseThrow(DatasetDeletion::missing);
  var scope=jdbc.sql("""
    SELECT EXISTS(SELECT 1 FROM auto_label_job WHERE dataset_id=:d AND status IN ('PENDING','RUNNING')
      AND (CAST(:s AS text) IS NULL OR requested_targets->>0=:s))
    OR EXISTS(SELECT 1 FROM scene_recording WHERE dataset_id=:d AND status IN ('PENDING','RUNNING')
      AND (CAST(:s AS text) IS NULL OR scene_token=:s))
    OR EXISTS(SELECT 1 FROM dataset_search_index WHERE dataset_id=:d AND status='RUNNING')
    OR EXISTS(SELECT 1 FROM dataset_upload_session WHERE id=:key AND status IN ('QUEUED','PROCESSING'))
    """).param("d",datasetId).param("s",scene,java.sql.Types.VARCHAR).param("key",key);
  if(scope.query(Boolean.class).single())
   throw new ResponseStatusException(HttpStatus.CONFLICT,"실행 중인 업로드·라벨링·검색 준비가 끝나면 삭제할 수 있습니다.");
  if(scene==null) {
   purgeDataset(datasetId,key);
   return;
  }
  jdbc.sql("""
    DELETE FROM label_override o WHERE o.dataset_id=:d AND (
      (o.target_type='ANNOTATION' AND EXISTS (SELECT 1 FROM gt_annotation g JOIN sample s
       ON s.dataset_id=g.dataset_id AND s.token=g.sample_token WHERE g.id=o.target_id AND s.scene_token=:s))
      OR (o.target_type='PREDICTION' AND EXISTS (SELECT 1 FROM predicted_annotation p JOIN sample s
       ON s.dataset_id=p.dataset_id AND s.token=p.sample_token WHERE p.id=o.target_id AND s.scene_token=:s)))
    """).param("d",datasetId).param("s",scene).update();
  jdbc.sql("DELETE FROM scene_recording WHERE dataset_id=:d AND scene_token=:s").param("d",datasetId).param("s",scene).update();
  jdbc.sql("DELETE FROM auto_label_job WHERE dataset_id=:d AND requested_targets->>0=:s").param("d",datasetId).param("s",scene).update();
  jdbc.sql("DELETE FROM scene WHERE id=:s AND dataset_id=:d").param("s",sceneId).param("d",datasetId).update();
 }
 private void purgeDataset(long datasetId,UUID key) {
  jdbc.sql("INSERT INTO upload_archive_cleanup(upload_id) VALUES(:id) ON CONFLICT DO NOTHING").param("id",key).update();
  for(String child:java.util.List.of("scene_recording","auto_label_job","scene","map_log","calibrated_sensor","object_instance")) {
   jdbc.sql("DELETE FROM "+child+" WHERE dataset_id=:d").param("d",datasetId).update();
  }
  jdbc.sql("DELETE FROM dataset WHERE id=:d").param("d",datasetId).update();
 }
 private static ResponseStatusException missing() {
  return new ResponseStatusException(HttpStatus.NOT_FOUND,"데이터를 찾을 수 없습니다.");
 }
}

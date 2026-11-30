package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.api.CodedError;
import com.example.demo.nuscenes.client.RecordingClient;
import com.example.demo.nuscenes.dto.AutoLabelDtos.Artifact;
import com.example.demo.nuscenes.dto.LabelRevisionDtos.*;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.*;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.ObjectNode;

/** Immutable, job-scoped snapshots of VESPA output. Original predictions and existing label_edit rows are untouched. */
@Service
public class LabelRevisionService {
 private record Document(long id,long datasetId,long jobId,long sceneId,String sceneName,String mappingName,String coordinateFrame,String scoreType) {}
 private record RevisionRow(long id,int version,Integer baseVersion,OffsetDateTime createdAt,String note,int boxCount,int deletedCount) {}
 private record RawBox(long predictionId,String sampleToken,String rawPayload) {}
 private final JdbcClient jdbc;
 private final TransactionTemplate tx;
 private final ObjectMapper json;
 private final RecordingClient recordings;

 public LabelRevisionService(JdbcClient jdbc,PlatformTransactionManager manager,ObjectMapper json,RecordingClient recordings) {
  this.jdbc=jdbc;this.tx=new TransactionTemplate(manager);this.json=json;this.recordings=recordings;
 }

 public RevisionList list(long jobId) {
  return tx.execute(s->{
   Document d=document(jobId,true);
   baseline(d);
   var rows=jdbc.sql("""
    SELECT r.id,r.revision_number AS version,r.base_revision_number AS base_version,r.created_at,r.note,r.box_count,
     (SELECT count(*) FROM vespa_label_revision_change c WHERE c.revision_id=r.id)::integer AS deleted_count
    FROM vespa_label_revision r WHERE r.document_id=:d ORDER BY r.revision_number
    """).param("d",d.id()).query(RevisionRow.class).list();
   int latest=rows.stream().mapToInt(RevisionRow::version).max().orElse(0);
   return new RevisionList(rows.stream().map(r->summary(d,r)).toList(),latest);
  });
 }

 public RevisionDetail get(long jobId,int version) {
  if(version<0) throw bad("INVALID_REVISION","Version must be zero or greater");
  return tx.execute(s->{
   Document d=document(jobId,true);
   baseline(d);
   return detail(d,revision(d,version));
  });
 }

 public SavedRevision save(long jobId,SaveRequest request) {
  if(request.baseVersion()<0 || request.expectedLatestVersion()<0) throw bad("INVALID_REVISION","Version must be zero or greater");
  if(request.deletedPredictionIds()==null) throw bad("INVALID_REQUEST","deletedPredictionIds is required");
  if(request.deletedPredictionIds().stream().anyMatch(Objects::isNull) || new HashSet<>(request.deletedPredictionIds()).size()!=request.deletedPredictionIds().size())
   throw bad("INVALID_DELETED_BOXES","Deleted prediction IDs must be positive and unique");
  String note=request.note()==null || request.note().isBlank()?null:request.note().strip();
  if(note!=null && note.length()>500) throw bad("INVALID_NOTE","Note must be at most 500 characters");
  return tx.execute(s->{
   Document d=document(jobId,true);
   baseline(d);
   int latest=latestVersion(d);
   if(request.expectedLatestVersion()!=latest) throw new CodedError(HttpStatus.CONFLICT,"REVISION_CONFLICT","A newer revision was saved. Reload the revision list before saving.");
   RevisionRow base=revision(d,request.baseVersion());
   Set<Long> deleted=new LinkedHashSet<>(request.deletedPredictionIds());
   Set<Long> baseIds=predictionIds(base.id());
   if(!baseIds.containsAll(deleted)) throw bad("BOX_NOT_IN_VERSION","A deleted prediction is not present in the selected base version");
   int next=latest+1;
   int count=base.boxCount()-deleted.size();
   long revisionId=jdbc.sql("""
    INSERT INTO vespa_label_revision(document_id,revision_number,base_revision_number,created_at,note,box_count)
    VALUES(:d,:v,:base,clock_timestamp(),:note,:count) RETURNING id
    """).param("d",d.id()).param("v",next).param("base",request.baseVersion()).param("note",note).param("count",count).query(Long.class).single();
   if(deleted.isEmpty()) {
    jdbc.sql("""
     INSERT INTO vespa_label_revision_prediction(revision_id,prediction_id,sample_token,box_index,detection_name,center_x,center_y,center_z,
      size_w,size_l,size_h,rotation_w,rotation_x,rotation_y,rotation_z,velocity_x,velocity_y,detection_score,attribute_name,raw_payload)
     SELECT :new,prediction_id,sample_token,box_index,detection_name,center_x,center_y,center_z,size_w,size_l,size_h,rotation_w,rotation_x,
      rotation_y,rotation_z,velocity_x,velocity_y,detection_score,attribute_name,raw_payload
     FROM vespa_label_revision_prediction WHERE revision_id=:base
     """).param("new",revisionId).param("base",base.id()).update();
   } else {
    jdbc.sql("""
     INSERT INTO vespa_label_revision_prediction(revision_id,prediction_id,sample_token,box_index,detection_name,center_x,center_y,center_z,
      size_w,size_l,size_h,rotation_w,rotation_x,rotation_y,rotation_z,velocity_x,velocity_y,detection_score,attribute_name,raw_payload)
     SELECT :new,prediction_id,sample_token,box_index,detection_name,center_x,center_y,center_z,size_w,size_l,size_h,rotation_w,rotation_x,
      rotation_y,rotation_z,velocity_x,velocity_y,detection_score,attribute_name,raw_payload
     FROM vespa_label_revision_prediction WHERE revision_id=:base AND prediction_id NOT IN (:deleted)
     """).param("new",revisionId).param("base",base.id()).param("deleted",deleted).update();
    jdbc.sql("""
     INSERT INTO vespa_label_revision_change(revision_id,prediction_id,sample_token,action)
     SELECT :new,prediction_id,sample_token,'DELETE' FROM vespa_label_revision_prediction
     WHERE revision_id=:base AND prediction_id IN (:deleted)
     """).param("new",revisionId).param("base",base.id()).param("deleted",deleted).update();
   }
   RevisionRow saved=revision(d,next);
   return new SavedRevision(summary(d,saved),next);
  });
 }

 public byte[] download(long jobId,int version) {
  RevisionDetail detail=get(jobId,version);
  try {
   ObjectNode root=json.createObjectNode();
   root.put("format","drivescene2label-label-revision/v1");
   root.put("jobId",jobId); root.put("datasetId",detail.datasetId()); root.put("sceneName",detail.revision().sceneName());
   root.put("version",detail.revision().version()); root.put("createdAt",detail.revision().createdAt().toString());
   if(detail.revision().note()!=null) root.put("note",detail.revision().note()); else root.putNull("note");
   root.put("mappingName",detail.mappingName()); root.put("coordinateFrame",detail.coordinateFrame()); root.put("scoreType",detail.scoreType());
   var tokens=root.putArray("sampleTokens");
   var bySample=root.putObject("results");
   for(String token:detail.sampleTokens()) { tokens.add(token); bySample.putArray(token); }
   for(RawBox box:rawBoxes(jobId,version)) {
    ObjectNode payload=(ObjectNode)json.readTree(box.rawPayload());
    payload.put("prediction_id",box.predictionId());
    var sample=bySample.get(box.sampleToken());
    ArrayNode rows=sample!=null && sample.isArray()?(ArrayNode)sample:bySample.putArray(box.sampleToken());
    rows.add(payload);
   }
   return json.writeValueAsBytes(root);
  } catch(Exception e) { throw new IllegalStateException("Could not serialize label revision",e); }
 }

 public String downloadFilename(long jobId,int version) {
  Document d=tx.execute(s->document(jobId,true));
  String safe=d.sceneName().replaceAll("[^A-Za-z0-9._-]","_");
  return safe+"-job-"+jobId+"-v"+version+"-labels.json";
 }

 /** Produces a Rerun blueprint that hides deleted prediction entities in the current revision and unsaved draft. */
 public byte[] blueprint(long jobId,int version,BlueprintRequest request) {
  List<Long> excluded=tx.execute(s->{
   Document d=document(jobId,true);
   baseline(d);
   RevisionRow current=revision(d,version);
   Set<Long> all=predictionIds(revision(d,0).id());
   Set<Long> active=predictionIds(current.id());
   Set<Long> draft=new LinkedHashSet<>(request.deletedPredictionIds());
   if(draft.size()!=request.deletedPredictionIds().size() || !active.containsAll(draft)) throw bad("BOX_NOT_IN_VERSION","Draft deletions must refer to boxes in the selected version");
   all.removeAll(active);
   all.addAll(draft);
   return all.stream().sorted().toList();
  });
  return recordings.blueprint(new AiBlueprintRequest(excluded,request.showGt(),request.showPredictions(),request.showNames(),!Boolean.FALSE.equals(request.showComparison())));
 }

 private Document document(long jobId,boolean lock) {
  if(jobId<=0) throw bad("INVALID_JOB_ID","jobId must be positive");
  jdbc.sql("""
   INSERT INTO vespa_label_document(dataset_id,job_id,scene_id)
   SELECT j.dataset_id,j.id,s.id FROM auto_label_job j JOIN scene s ON s.dataset_id=j.dataset_id AND s.token=j.requested_targets->>0
   WHERE j.id=:j AND j.status='COMPLETED' AND j.target_type='SCENE' AND jsonb_array_length(j.requested_targets)=1
   ON CONFLICT(dataset_id,job_id) DO NOTHING
   """).param("j",jobId).update();
  String suffix=lock?" FOR UPDATE OF d":"";
  var found=jdbc.sql("""
   SELECT d.id,d.dataset_id,d.job_id,d.scene_id,s.name AS scene_name,j.mapping_name,j.coordinate_frame,j.score_type
   FROM vespa_label_document d JOIN scene s ON s.dataset_id=d.dataset_id AND s.id=d.scene_id
   JOIN auto_label_job j ON j.dataset_id=d.dataset_id AND j.id=d.job_id WHERE d.job_id=:j
   """+suffix).param("j",jobId).query(Document.class).optional();
  if(found.isPresent()) return found.get();
  var status=jdbc.sql("SELECT status,target_type FROM auto_label_job WHERE id=:j").param("j",jobId).query((rs,n)->new String[]{rs.getString(1),rs.getString(2)}).optional();
  if(status.isEmpty()) throw new org.springframework.web.server.ResponseStatusException(HttpStatus.NOT_FOUND,"Job not found");
  if(!"COMPLETED".equals(status.get()[0])) throw new CodedError(HttpStatus.CONFLICT,"JOB_NOT_COMPLETED","Only completed jobs can have label revisions");
  throw new org.springframework.web.server.ResponseStatusException(HttpStatus.NOT_FOUND,"Scene not found for job");
 }

 private void baseline(Document d) {
  var inserted=jdbc.sql("""
   INSERT INTO vespa_label_revision(document_id,revision_number,base_revision_number,created_at,note,box_count)
   SELECT d.id,0,NULL,j.completed_at,NULL,(SELECT count(*) FROM predicted_annotation p WHERE p.job_id=j.id)::integer
   FROM vespa_label_document d JOIN auto_label_job j ON j.dataset_id=d.dataset_id AND j.id=d.job_id WHERE d.id=:d
   ON CONFLICT(document_id,revision_number) DO NOTHING RETURNING id
   """).param("d",d.id()).query(Long.class).optional();
  if(inserted.isPresent()) jdbc.sql("""
   INSERT INTO vespa_label_revision_prediction(revision_id,prediction_id,sample_token,box_index,detection_name,center_x,center_y,center_z,
    size_w,size_l,size_h,rotation_w,rotation_x,rotation_y,rotation_z,velocity_x,velocity_y,detection_score,attribute_name,raw_payload)
   SELECT :r,id,sample_token,box_index,detection_name,center_x,center_y,center_z,size_w,size_l,size_h,rotation_w,rotation_x,rotation_y,rotation_z,
    velocity_x,velocity_y,detection_score,attribute_name,raw_payload FROM predicted_annotation WHERE job_id=:j
   """).param("r",inserted.get()).param("j",d.jobId()).update();
 }

 private RevisionRow revision(Document d,int version) {
  return jdbc.sql("""
   SELECT r.id,r.revision_number AS version,r.base_revision_number AS base_version,r.created_at,r.note,r.box_count,
    (SELECT count(*) FROM vespa_label_revision_change c WHERE c.revision_id=r.id)::integer AS deleted_count
   FROM vespa_label_revision r WHERE r.document_id=:d AND r.revision_number=:v
   """).param("d",d.id()).param("v",version).query(RevisionRow.class).optional()
   .orElseThrow(()->new org.springframework.web.server.ResponseStatusException(HttpStatus.NOT_FOUND,"Label revision not found"));
 }

 private int latestVersion(Document d) {
  return jdbc.sql("SELECT COALESCE(max(revision_number),0) FROM vespa_label_revision WHERE document_id=:d").param("d",d.id()).query(Integer.class).single();
 }
 private Set<Long> predictionIds(long revisionId) {
  return new LinkedHashSet<>(jdbc.sql("SELECT prediction_id FROM vespa_label_revision_prediction WHERE revision_id=:r ORDER BY sample_token,box_index")
   .param("r",revisionId).query(Long.class).list());
 }

 private RevisionDetail detail(Document d,RevisionRow r) {
  var boxes=jdbc.sql("""
   SELECT prediction_id AS id,sample_token,box_index,detection_name,center_x,center_y,center_z,size_w,size_l,size_h,rotation_w,rotation_x,rotation_y,rotation_z,
    velocity_x,velocity_y,detection_score,attribute_name
   FROM vespa_label_revision_prediction WHERE revision_id=:r ORDER BY sample_token,box_index
   """).param("r",r.id()).query(Prediction.class).list();
  var tokens=jdbc.sql("SELECT sample_token FROM auto_label_job_sample WHERE job_id=:j ORDER BY sample_token").param("j",d.jobId()).query(String.class).list();
  var deleted=jdbc.sql("""
   SELECT base.prediction_id FROM vespa_label_revision_prediction base
   LEFT JOIN vespa_label_revision_prediction current ON current.revision_id=:current AND current.prediction_id=base.prediction_id
   WHERE base.revision_id=:base AND current.prediction_id IS NULL ORDER BY base.sample_token,base.box_index
   """).param("current",r.id()).param("base",revision(d,0).id()).query(Long.class).list();
  var changes=jdbc.sql("SELECT prediction_id,sample_token,action FROM vespa_label_revision_change WHERE revision_id=:r ORDER BY sample_token,prediction_id")
   .param("r",r.id()).query(RevisionChange.class).list();
  var artifacts=jdbc.sql("SELECT id,artifact_type,storage_key,relative_path,checksum,content_type FROM auto_label_artifact WHERE job_id=:j ORDER BY id")
   .param("j",d.jobId()).query(Artifact.class).list();
  return new RevisionDetail(summary(d,r),d.datasetId(),d.mappingName(),d.coordinateFrame(),d.scoreType(),tokens,boxes,deleted,changes,artifacts);
 }

 private List<RawBox> rawBoxes(long jobId,int version) {
  return tx.execute(s->{
   Document d=document(jobId,true); baseline(d); RevisionRow r=revision(d,version);
   return jdbc.sql("SELECT prediction_id AS prediction_id,sample_token,raw_payload::text AS raw_payload FROM vespa_label_revision_prediction WHERE revision_id=:r ORDER BY sample_token,box_index")
    .param("r",r.id()).query(RawBox.class).list();
  });
 }

 private RevisionSummary summary(Document d,RevisionRow r) {
  return new RevisionSummary(d.jobId(),d.sceneName(),r.version(),r.baseVersion(),r.createdAt().withOffsetSameInstant(ZoneOffset.UTC),r.note(),r.boxCount(),r.deletedCount());
 }
 private static CodedError bad(String code,String message) { return new CodedError(HttpStatus.BAD_REQUEST,code,message); }
}

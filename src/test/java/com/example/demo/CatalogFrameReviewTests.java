package com.example.demo;
import java.util.*;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.web.servlet.MockMvc;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;
import static org.assertj.core.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** Camera-frame label review: original result untouched, owner scope, version/result-key conflicts, idempotent replay, stale reviews, download, cascade. */
@SpringBootTest(properties={"auto-label.worker.enabled=false","system-status.check-workers=false","recording.worker.enabled=false",
 "spring.datasource.url=${TEST_DB_URL:jdbc:postgresql://localhost:55432/drivescene_test}",
 "spring.datasource.username=${TEST_DB_USERNAME:drivescene}","spring.datasource.password=${TEST_DB_PASSWORD:}","nuscenes.import.enabled=false"})
@AutoConfigureMockMvc
class CatalogFrameReviewTests {
 static final ObjectMapper JSON=new ObjectMapper();
 static final String RESULT="""
  {"width":640,"height":480,"geometryVersion":2,"elapsedSeconds":1.5,
   "labels":[
    {"name":"car","score":1.0,"box":[1,2,30,40],"worldBox":{"translation":[10,0,0],"size":[2,4,1.5],"detection_name":"car"}},
    {"name":"pedestrian","score":1.0,"box":[50,60,70,90],"worldBox":{"translation":[7,1,0],"size":[0.6,0.6,1.7],"detection_name":"pedestrian"}},
    {"name":"bicycle","score":1.0,"box":[100,110,130,150],"worldBox":{"translation":[9,-2,0],"size":[0.6,1.8,1.2],"detection_name":"bicycle"}}],
   "boxes3d":[{"translation":[10,0,0],"size":[2,4,1.5],"detection_name":"car"},
    {"translation":[-5,0,0],"size":[2,4,1.5],"detection_name":"car"},
    {"translation":[7,1,0],"size":[0.6,0.6,1.7],"detection_name":"pedestrian"},
    {"translation":[9,-2,0],"size":[0.6,1.8,1.2],"detection_name":"bicycle"}]}""";
 @Autowired MockMvc mvc; @Autowired JdbcClient jdbc;
 final List<Long> datasets=new ArrayList<>(); final List<UUID> sessions=new ArrayList<>();
 long dataset,frame,idleFrame,foreignDataset,foreignFrame;

 @BeforeEach void seed() {
  dataset=dataset("local"); frame=frame(dataset,"a.png"); idleFrame=frame(dataset,"b.png");
  foreignDataset=dataset("user:other"); foreignFrame=frame(foreignDataset,"c.png");
  label(frame,"COMPLETED",RESULT); label(foreignFrame,"COMPLETED",RESULT);
 }
 @AfterEach void cleanup() {
  for(long d:datasets) jdbc.sql("DELETE FROM dataset WHERE id=:d").param("d",d).update();
  for(UUID s:sessions) jdbc.sql("DELETE FROM dataset_upload_session WHERE id=:s").param("s",s).update();
 }
 long dataset(String owner) {
  UUID session=UUID.randomUUID(); sessions.add(session);
  jdbc.sql("INSERT INTO dataset_upload_session(id,filename,size_bytes,status,owner_id) VALUES(:id,'kitti.zip',1,'COMPLETED',:o)")
   .param("id",session).param("o",owner).update();
  long id=jdbc.sql("INSERT INTO dataset(name,version,storage_key,root_relative_path,source_checksum) VALUES(:n,'kitti-object-camera','local',:r,'test') RETURNING id")
   .param("n","review-"+UUID.randomUUID()).param("r",session.toString()).query(Long.class).single();
  datasets.add(id); return id;
 }
 long frame(long d,String image) {
  return jdbc.sql("INSERT INTO camera_catalog_frame(dataset_id,split,image_path,width,height) VALUES(:d,'training',:i,640,480) RETURNING id")
   .param("d",d).param("i",image).query(Long.class).single();
 }
 void label(long f,String status,String result) {
  jdbc.sql("INSERT INTO catalog_frame_label(frame_id,status,result) VALUES(:f,:s,CAST(:r AS jsonb)) ON CONFLICT(frame_id) DO UPDATE SET status=:s,result=CAST(:r AS jsonb)")
   .param("f",f).param("s",status).param("r",result).update();
 }
 String url(long d,long f) { return "/api/datasets/"+d+"/camera-frames/"+f+"/label"; }
 JsonNode call(org.springframework.test.web.servlet.RequestBuilder request,int status) throws Exception {
  return JSON.readTree(mvc.perform(request).andExpect(status().is(status)).andReturn().getResponse().getContentAsString());
 }
 JsonNode state() throws Exception { return call(get(url(dataset,frame)),200); }
 JsonNode save(String key,int version,String changes,int status) throws Exception {
  return call(put(url(dataset,frame)+"/review").contentType("application/json")
   .content("{\"resultKey\":\""+key+"\",\"expectedVersion\":"+version+",\"changes\":"+changes+"}"),status);
 }
 static List<String> values(JsonNode array,String field) {
  var out=new ArrayList<String>(); for(JsonNode n:array) out.add(n.path(field).asText()); return out;
 }
 String storedResult(long f) {
  return jdbc.sql("SELECT result::text FROM catalog_frame_label WHERE frame_id=:f").param("f",f).query(String.class).single();
 }

 @Test void labelStateCarriesReviewOnlyWhenAResultExists() throws Exception {
  assertThat(call(get(url(dataset,idleFrame)),200).path("review").isNull()).isTrue();
  var review=state().path("review");
  String md5=jdbc.sql("SELECT md5(result::text) FROM catalog_frame_label WHERE frame_id=:f").param("f",frame).query(String.class).single();
  assertThat(review.path("resultKey").asText()).isEqualTo(md5);
  assertThat(review.path("version").asInt()).isZero();
  assertThat(review.path("deleted").size()).isZero();
  assertThat(review.path("staleCount").asInt()).isZero();
  assertThat(state().path("result").path("labels").size()).isEqualTo(3);
 }

 @Test void saveDeletesAndRestoresWithoutTouchingTheOriginalResult() throws Exception {
  String before=storedResult(frame), key=state().path("review").path("resultKey").asText();
  var saved=save(key,0,"[{\"index\":2,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"},{\"index\":0,\"deleted\":true,\"reason\":\"DUPLICATE\"}]",200);
  assertThat(saved.path("version").asInt()).isEqualTo(1);
  assertThat(saved.path("applied").asInt()).isEqualTo(2);
  assertThat(saved.path("deleted").toString()).isEqualTo("[{\"index\":0,\"reason\":\"DUPLICATE\"},{\"index\":2,\"reason\":\"FALSE_POSITIVE\"}]");
  var reloaded=state();
  assertThat(reloaded.path("review").path("version").asInt()).isEqualTo(1);
  assertThat(reloaded.path("review").path("deleted").size()).isEqualTo(2);
  assertThat(storedResult(frame)).isEqualTo(before);
  var restored=save(key,1,"[{\"index\":2,\"deleted\":false}]",200);
  assertThat(restored.path("version").asInt()).isEqualTo(2);
  assertThat(restored.path("deleted").toString()).isEqualTo("[{\"index\":0,\"reason\":\"DUPLICATE\"}]");
  var log=jdbc.sql("SELECT label_name||':'||action||':'||COALESCE(reason,'-')||':v'||version||':'||created_by FROM catalog_frame_label_review_log WHERE frame_id=:f ORDER BY id")
   .param("f",frame).query(String.class).list();
  assertThat(log).containsExactly("bicycle:DELETE:FALSE_POSITIVE:v1:local","car:DELETE:DUPLICATE:v1:local","bicycle:RESTORE:-:v2:local");
  assertThat(storedResult(frame)).isEqualTo(before);
 }

 @Test void replayingTheSameSaveAppliesNothingAndKeepsTheVersion() throws Exception {
  String key=state().path("review").path("resultKey").asText(), body="[{\"index\":1,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"}]";
  assertThat(save(key,0,body,200).path("version").asInt()).isEqualTo(1);
  var replay=save(key,0,body,200);
  assertThat(replay.path("applied").asInt()).isZero();
  assertThat(replay.path("version").asInt()).isEqualTo(1);
  assertThat(save(key,1,"[{\"index\":1,\"deleted\":true}]",200).path("version").asInt()).isEqualTo(1);
  assertThat(jdbc.sql("SELECT count(*) FROM catalog_frame_label_review_log WHERE frame_id=:f").param("f",frame).query(Long.class).single()).isOne();
 }

 @Test void conflictingSavesAndChangedOrUnreadyResultsAreRejected() throws Exception {
  String key=state().path("review").path("resultKey").asText();
  save(key,0,"[{\"index\":0,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"}]",200);
  assertThat(save(key,0,"[{\"index\":1,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"}]",409).path("code").asText()).isEqualTo("VERSION_CONFLICT");
  assertThat(save("not-the-key",1,"[{\"index\":1,\"deleted\":true}]",409).path("code").asText()).isEqualTo("RESULT_CHANGED");
  jdbc.sql("UPDATE catalog_frame_label SET status='RUNNING' WHERE frame_id=:f").param("f",frame).update();
  assertThat(save(key,1,"[{\"index\":1,\"deleted\":true}]",409).path("code").asText()).isEqualTo("LABEL_NOT_READY");
  assertThat(call(put(url(dataset,idleFrame)+"/review").contentType("application/json")
   .content("{\"resultKey\":\"x\",\"expectedVersion\":0,\"changes\":[]}"),409).path("code").asText()).isEqualTo("LABEL_NOT_READY");
 }

 @Test void invalidChangesAreRejected() throws Exception {
  String key=state().path("review").path("resultKey").asText();
  assertThat(save(key,0,"[{\"index\":3,\"deleted\":true}]",400).path("code").asText()).isEqualTo("INVALID_LABEL_INDEX");
  assertThat(save(key,0,"[{\"index\":1,\"deleted\":true},{\"index\":1,\"deleted\":false}]",400).path("code").asText()).isEqualTo("DUPLICATE_LABEL_INDEX");
  assertThat(save(key,0,"[{\"index\":-1,\"deleted\":true}]",400).path("code").asText()).isEqualTo("INVALID_REQUEST");
  assertThat(save(key,0,"[{\"index\":1,\"deleted\":true,\"reason\":\"LOOKS_ODD\"}]",400).path("code").asText()).isEqualTo("INVALID_REQUEST");
  assertThat(save(key,0,"[{\"index\":1}]",400).path("code").asText()).isEqualTo("INVALID_REQUEST");
  var many=new StringJoiner(",","[","]");
  for(int i=0;i<1001;i++) many.add("{\"index\":"+i+",\"deleted\":true}");
  assertThat(save(key,0,many.toString(),400).path("code").asText()).isEqualTo("INVALID_REQUEST");
  assertThat(jdbc.sql("SELECT count(*) FROM catalog_frame_label_review_log WHERE frame_id=:f").param("f",frame).query(Long.class).single()).isZero();
 }

 @Test void anotherOwnersFrameIsNotFound() throws Exception {
  String key=jdbc.sql("SELECT md5(result::text) FROM catalog_frame_label WHERE frame_id=:f").param("f",foreignFrame).query(String.class).single();
  call(put(url(foreignDataset,foreignFrame)+"/review").contentType("application/json")
   .content("{\"resultKey\":\""+key+"\",\"expectedVersion\":0,\"changes\":[{\"index\":0,\"deleted\":true}]}"),404);
  call(put(url(dataset,foreignFrame)+"/review").contentType("application/json")
   .content("{\"resultKey\":\""+key+"\",\"expectedVersion\":0,\"changes\":[{\"index\":0,\"deleted\":true}]}"),404);
  call(get(url(foreignDataset,foreignFrame)+"/reviewed"),404);
  assertThat(jdbc.sql("SELECT count(*) FROM catalog_frame_label_review WHERE frame_id=:f").param("f",foreignFrame).query(Long.class).single()).isZero();
 }

 @Test void regeneratedResultLeavesOldReviewStale() throws Exception {
  String oldKey=state().path("review").path("resultKey").asText();
  save(oldKey,0,"[{\"index\":0,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"}]",200);
  label(frame,"COMPLETED",RESULT.replace("\"elapsedSeconds\":1.5","\"elapsedSeconds\":2.5"));
  var review=state().path("review");
  String newKey=review.path("resultKey").asText();
  assertThat(newKey).isNotEqualTo(oldKey);
  assertThat(review.path("deleted").size()).isZero();
  assertThat(review.path("staleCount").asInt()).isOne();
  assertThat(review.path("version").asInt()).isEqualTo(1);
  assertThat(save(oldKey,1,"[{\"index\":1,\"deleted\":true}]",409).path("code").asText()).isEqualTo("RESULT_CHANGED");
  var saved=save(newKey,1,"[{\"index\":1,\"deleted\":true,\"reason\":\"WRONG_CLASS\"}]",200);
  assertThat(saved.path("version").asInt()).isEqualTo(2);
  assertThat(saved.path("staleCount").asInt()).isOne();
  assertThat(saved.path("deleted").toString()).isEqualTo("[{\"index\":1,\"reason\":\"WRONG_CLASS\"}]");
 }

 @Test void reviewedDownloadDropsDeletedLabelsAndTheirWorldBoxes() throws Exception {
  call(get(url(dataset,idleFrame)+"/reviewed"),409);
  String key=state().path("review").path("resultKey").asText();
  save(key,0,"[{\"index\":1,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"}]",200);
  var response=mvc.perform(get(url(dataset,frame)+"/reviewed")).andExpect(status().isOk())
   .andExpect(header().string("Content-Disposition","attachment; filename=\"frame-"+frame+"-reviewed-v1.json\"")).andReturn().getResponse();
  var body=JSON.readTree(response.getContentAsString());
  assertThat(values(body.path("labels"),"name")).containsExactly("car","bicycle");
  assertThat(values(body.path("boxes3d"),"detection_name")).containsExactly("car","bicycle");
  assertThat(body.path("boxes3d").size()).isEqualTo(2);
  assertThat(body.path("review").path("deletedIndices").toString()).isEqualTo("[1]");
  assertThat(body.path("width").asInt()).isEqualTo(640);
 }

 @Test void deletingTheDatasetRemovesItsReview() throws Exception {
  String key=state().path("review").path("resultKey").asText();
  save(key,0,"[{\"index\":0,\"deleted\":true,\"reason\":\"FALSE_POSITIVE\"}]",200);
  jdbc.sql("DELETE FROM dataset WHERE id=:d").param("d",dataset).update();
  for(String table:List.of("catalog_frame_label_review","catalog_frame_label_deletion","catalog_frame_label_review_log"))
   assertThat(jdbc.sql("SELECT count(*) FROM "+table+" WHERE frame_id=:f").param("f",frame).query(Long.class).single()).as(table).isZero();
 }
}

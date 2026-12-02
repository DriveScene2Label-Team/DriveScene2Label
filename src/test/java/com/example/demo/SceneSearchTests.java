package com.example.demo;

import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.annotation.Transactional;
import static org.assertj.core.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties={
 "search.exact-optimization-enabled=true",
 "auto-label.worker.enabled=false","recording.worker.enabled=false",
 "spring.datasource.url=${TEST_DB_URL:jdbc:postgresql://localhost:55432/drivescene_test}",
 "spring.datasource.username=${TEST_DB_USERNAME:drivescene}",
 "spring.datasource.password=${TEST_DB_PASSWORD:}", "nuscenes.import.enabled=false"})
@AutoConfigureMockMvc
@Transactional
class SceneSearchTests {
 private static final String MODEL="ViT-L-14-quickgelu/openai", PREPROCESS="lr-square-crop-mean";
 private static final AtomicReference<String> RESPONSE=new AtomicReference<>();
 private static final AtomicReference<String> REQUEST=new AtomicReference<>();
 private static final AtomicInteger STATUS=new AtomicInteger(200), CALLS=new AtomicInteger();
 // POST /embedding/images: 404 here means "route missing" (an older AI server), so Spring falls back to single calls.
 private static final AtomicInteger BATCH_ROUTE=new AtomicInteger(200);
 private static final AtomicReference<String> BATCH_ERROR_PATH=new AtomicReference<>();
 private static final java.util.List<Integer> BATCH_SIZES=java.util.Collections.synchronizedList(new java.util.ArrayList<>());
 private static HttpServer AI=startAi();
 private static HttpServer startAi() {
  try {
   var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
   server.createContext("/embedding/",exchange->{
    CALLS.incrementAndGet();
    REQUEST.set(exchange.getRequestMethod()+" "+new String(exchange.getRequestBody().readAllBytes(),StandardCharsets.UTF_8));
    byte[] body=RESPONSE.get().getBytes(StandardCharsets.UTF_8);
    exchange.getResponseHeaders().set("Content-Type","application/json");
    exchange.sendResponseHeaders(STATUS.get(),body.length);
    try(var output=exchange.getResponseBody()) { output.write(body); }
   });
   server.createContext("/embedding/images",exchange->{
    CALLS.incrementAndGet();
    String request=new String(exchange.getRequestBody().readAllBytes(),StandardCharsets.UTF_8);
    REQUEST.set(exchange.getRequestMethod()+" "+request);
    var paths=new java.util.ArrayList<String>();
    var m=java.util.regex.Pattern.compile("\"(samples/[^\"]+)\"").matcher(request);
    while(m.find()) paths.add(m.group(1));
    BATCH_SIZES.add(paths.size());
    int status=BATCH_ROUTE.get()!=200?BATCH_ROUTE.get():STATUS.get();
    String body=status==404?"{\"detail\":\"Not Found\"}":status!=200?"{\"detail\":{\"code\":\"X\",\"message\":\"x\"}}":
     paths.stream().map(p->p.equals(BATCH_ERROR_PATH.get())
       ?"{\"image_path\":\""+p+"\",\"embedding\":null,\"error\":{\"status\":400,\"code\":\"INVALID_IMAGE\",\"message\":\"File is not a readable image.\"}}"
       :"{\"image_path\":\""+p+"\",\"embedding\":"+vector(1)+",\"error\":null}")
      .collect(java.util.stream.Collectors.joining(",","{\"model_name\":\""+MODEL+"\",\"dimension\":768,\"preprocess\":\""+PREPROCESS+"\",\"results\":[","]}"));
    byte[] bytes=body.getBytes(StandardCharsets.UTF_8);
    exchange.getResponseHeaders().set("Content-Type","application/json");
    exchange.sendResponseHeaders(status,bytes.length);
    try(var output=exchange.getResponseBody()) { output.write(bytes); }
   });
   server.start(); return server;
  } catch(Exception e) { throw new IllegalStateException(e); }
 }
 @DynamicPropertySource static void aiProperties(DynamicPropertyRegistry registry) {
  registry.add("ai-server.base-url",SceneSearchTests::aiUrl);
 }
 private static synchronized String aiUrl() {
  // Each inherited test class has a separate Spring context and closes its fake server.
  if(AI==null) AI=startAi();
  return "http://127.0.0.1:"+AI.getAddress().getPort();
 }
 @AfterAll static synchronized void stopAi() { if(AI!=null) { AI.stop(0); AI=null; } }
 @BeforeEach void resetAi() { STATUS.set(200); RESPONSE.set(aiResponse()); CALLS.set(0); BATCH_ROUTE.set(200); BATCH_ERROR_PATH.set(null); BATCH_SIZES.clear(); }
 /** BatchedSceneSearchTests runs every test here with embedding.index-batch-enabled=true (C2). */
 protected boolean batched() { return false; }
 @Autowired JdbcClient jdbc;
 @Autowired MockMvc mvc;
 @Autowired com.example.demo.nuscenes.service.DatasetSearchIndexService indexes;
 @Autowired com.example.demo.nuscenes.storage.DatasetStorage storage;
 @Autowired com.example.demo.nuscenes.service.ImageEmbeddingService imageEmbeddings;
 @Autowired com.example.demo.nuscenes.repository.ImageEmbeddingRepository imageRepository;
 @Autowired com.example.demo.nuscenes.repository.SceneSearchRepository searchRepository;
 @Autowired org.springframework.transaction.PlatformTransactionManager transactions;
 @org.springframework.beans.factory.annotation.Value("${search.exact-optimization-enabled:false}") boolean optimizedSearch;

 @Test
 @Transactional(propagation=org.springframework.transaction.annotation.Propagation.NOT_SUPPORTED)
 void searchPlanOverrideEndsWithTransaction() {
  String before=jdbc.sql("SHOW plan_cache_mode").query(String.class).single();
  var transaction=new org.springframework.transaction.support.TransactionTemplate(transactions);
  transaction.setReadOnly(true);
  transaction.execute(status->{
   searchRepository.search(vector(1),MODEL,PREPROCESS,null,10,"MAX",3,true);
   assertThat(jdbc.sql("SHOW plan_cache_mode").query(String.class).single())
    .isEqualTo(optimizedSearch?"force_custom_plan":before);
   return null;
  });
  assertThat(jdbc.sql("SHOW plan_cache_mode").query(String.class).single()).isEqualTo(before);
 }

 private static String vector(double cosine) {
  var b=new StringBuilder("[").append(cosine).append(',').append(Math.sqrt(1-cosine*cosine));
  for(int i=2;i<768;i++) b.append(",0");
  return b.append(']').toString();
 }
 private static String aiResponse() { return "{\"model_name\":\""+MODEL+"\",\"dimension\":768,\"preprocess\":\"clip-text-tokenizer\",\"embedding\":"+vector(1)+"}"; }
 private long dataset(String version) {
  long id=jdbc.sql("INSERT INTO dataset(name,version,storage_key,root_relative_path,source_checksum) VALUES('search-test',:v,'test','.','test') RETURNING id")
    .param("v",version).query(Long.class).single();
  jdbc.sql("INSERT INTO capture_log(dataset_id,token,logfile,location,date_captured,vehicle,raw_payload) VALUES(:d,'log','test','test','test','test','{}')").param("d",id).update();
  jdbc.sql("INSERT INTO sensor(dataset_id,token,channel,modality,raw_payload) VALUES(:d,'sensor','CAM_FRONT','camera','{}')").param("d",id).update();
  jdbc.sql("INSERT INTO calibrated_sensor(dataset_id,token,sensor_token,translation_x,translation_y,translation_z,rotation_w,rotation_x,rotation_y,rotation_z,raw_payload) VALUES(:d,'cal','sensor',0,0,0,1,0,0,0,'{}')").param("d",id).update();
  jdbc.sql("INSERT INTO ego_pose(dataset_id,token,timestamp_us,translation_x,translation_y,translation_z,rotation_w,rotation_x,rotation_y,rotation_z,raw_payload) VALUES(:d,'pose',1,0,0,0,1,0,0,0,'{}')").param("d",id).update();
  return id;
 }
 private void scene(long dataset,String token,String name,double... similarities) {
  jdbc.sql("INSERT INTO scene(dataset_id,token,log_token,name,description,nbr_samples,first_sample_token,last_sample_token,raw_payload) VALUES(:d,:t,'log',:n,'test scene',1,:s,:s,'{}')")
    .param("d",dataset).param("t",token).param("n",name).param("s","sample-"+token).update();
  jdbc.sql("INSERT INTO sample(dataset_id,token,scene_token,timestamp_us,raw_payload) VALUES(:d,:s,:t,1,'{}')")
    .param("d",dataset).param("s","sample-"+token).param("t",token).update();
  for(int i=0;i<similarities.length;i++) image(dataset,token,i,similarities[i],true,MODEL,PREPROCESS);
 }
 private void image(long dataset,String scene,int number,double similarity,boolean keyframe,String model,String preprocess) {
  String token=scene+"-file-"+number;
  jdbc.sql("INSERT INTO sample_data(dataset_id,token,sample_token,ego_pose_token,calibrated_sensor_token,relative_path,fileformat,timestamp_us,is_key_frame,width,height,raw_payload) VALUES(:d,:t,:s,'pose','cal',:p,'jpg',1,:key,1600,900,'{}')")
    .param("d",dataset).param("t",token).param("s","sample-"+scene).param("p","samples/"+token+".jpg").param("key",keyframe).update();
  jdbc.sql("INSERT INTO image_embedding(dataset_id,sample_data_token,model_name,preprocess,embedding) VALUES(:d,:t,:m,:p,CAST(:v AS vector))")
    .param("d",dataset).param("t",token).param("m",model).param("p",preprocess).param("v",vector(similarity)).update();
 }
 @Test void imageStoreSkipOverwriteAndValidation() throws Exception {
  long d=dataset("image-write"); scene(d,"a","A",1);
  jdbc.sql("UPDATE dataset SET storage_key='nuscenes' WHERE id=:d").param("d",d).update();
  long id=jdbc.sql("SELECT id FROM sample_data WHERE dataset_id=:d").param("d",d).query(Long.class).single();
  jdbc.sql("DELETE FROM image_embedding WHERE dataset_id=:d").param("d",d).update();
  RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS));
  mvc.perform(post("/api/sensor-files/{id}/embedding",id)).andExpect(status().isOk()).andExpect(jsonPath("$.status").value("STORED"));
  assertThat(REQUEST.get()).contains("image_path","samples/a-file-0.jpg",PREPROCESS);
  mvc.perform(post("/api/sensor-files/{id}/embedding",id)).andExpect(status().isOk()).andExpect(jsonPath("$.status").value("SKIPPED"));
  assertThat(CALLS.get()).isEqualTo(1);
  RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS).replace(vector(1),vector(.5)));
  mvc.perform(post("/api/sensor-files/{id}/embedding",id).param("overwrite","true")).andExpect(status().isOk());
  assertThat(jdbc.sql("SELECT count(*) FROM image_embedding WHERE dataset_id=:d").param("d",d).query(Long.class).single()).isEqualTo(1);
  assertThat(jdbc.sql("SELECT embedding <=> CAST(:v AS vector) FROM image_embedding WHERE dataset_id=:d").param("v",vector(.5)).param("d",d).query(Double.class).single()).isCloseTo(0,within(1e-6));
  RESPONSE.set(aiResponse());
  mvc.perform(post("/api/sensor-files/{id}/embedding",id).param("overwrite","true")).andExpect(status().isBadGateway());
  STATUS.set(404);
  mvc.perform(post("/api/sensor-files/{id}/embedding",id).param("overwrite","true")).andExpect(status().isNotFound());
 }
 @Test void emptySceneSearchAndMissingRequest() throws Exception {
  mvc.perform(get("/api/search/scenes").param("q","road")).andExpect(status().isOk()).andExpect(jsonPath("$.scenes.length()").value(0));
  mvc.perform(get("/api/search/scenes")).andExpect(status().isBadRequest()).andExpect(jsonPath("$.code").value("INVALID_REQUEST"));
 }
 @Test void pendingSnapshotNeverOverwritesAConcurrentStoredVector() {
  long d=dataset("pending-race"); scene(d,"a","A",.5);
  jdbc.sql("UPDATE dataset SET storage_key='nuscenes' WHERE id=:d").param("d",d).update();
  long id=jdbc.sql("SELECT id FROM sample_data WHERE dataset_id=:d").param("d",d).query(Long.class).single();
  var source=imageRepository.source(id).orElseThrow();
  // The pending snapshot is stale: another writer has stored a different valid vector.
  RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS));
  assertThat(imageEmbeddings.embedPending(id,source).status()).isEqualTo("SKIPPED");
  assertThat(CALLS.get()).isEqualTo(1);
  assertThat(jdbc.sql("SELECT count(*) FROM image_embedding WHERE dataset_id=:d").param("d",d).query(Long.class).single()).isEqualTo(1);
  assertThat(jdbc.sql("SELECT embedding <=> CAST(:v AS vector) FROM image_embedding WHERE dataset_id=:d").param("v",vector(.5)).param("d",d).query(Double.class).single()).isCloseTo(0,within(1e-6));
 }
 @Test void catalogFramesIndexSearchAndRetryWithOneVectorPerPhoto() throws Exception {
  long d=dataset("camvid-segnet");
  String key=java.util.UUID.randomUUID().toString();
  String path="samples/catalog-frame.png";
  var photo=storage.uploads().resolve("datasets").resolve(key).resolve(path);
  java.nio.file.Files.createDirectories(photo.getParent());
  java.nio.file.Files.writeString(photo,"CLIP test stub");
  try {
   jdbc.sql("UPDATE dataset SET storage_key='uploads',root_relative_path=:k WHERE id=:d").param("k",key).param("d",d).update();
   jdbc.sql("INSERT INTO camera_catalog_frame(dataset_id,split,image_path,mask_path,width,height) VALUES(:d,'train',:p,'trainannot/labels.png',8,6)")
     .param("d",d).param("p",path).update();
   RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS));
   indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(d).indexedImages()).isEqualTo(1);
   assertThat(indexes.enqueue(d).status()).isEqualTo("COMPLETED");
   assertThat(indexes.claim()).isEmpty();
   RESPONSE.set(aiResponse());
   mvc.perform(get("/api/datasets/{id}/camera-frames/search",d).param("q","road").param("limit","1"))
     .andExpect(status().isOk()).andExpect(jsonPath("$[0].imagePath").value(path));
  } finally {
   java.nio.file.Files.deleteIfExists(photo);
   java.nio.file.Files.deleteIfExists(photo.getParent());
   java.nio.file.Files.deleteIfExists(photo.getParent().getParent());
  }
 }
 @Test void uploadedSearchIndexRetriesOnlyMissingKeyframes() throws Exception {
  long d=dataset("uploaded-index"); scene(d,"a","A",1,.8);
  String key=java.util.UUID.randomUUID().toString();
  jdbc.sql("UPDATE dataset SET storage_key='uploads',root_relative_path=:k WHERE id=:d").param("k",key).param("d",d).update();
  var file=storage.uploads().resolve("datasets").resolve(key).resolve("samples/a-file-1.jpg");
  java.nio.file.Files.createDirectories(file.getParent());java.nio.file.Files.writeString(file,"AI is stubbed; backend validates the scoped path");
  jdbc.sql("DELETE FROM image_embedding WHERE dataset_id=:d AND sample_data_token='a-file-1'").param("d",d).update();
  image(d,"a",10,.5,false,MODEL,PREPROCESS);
  try {
   mvc.perform(get("/api/datasets/{id}/search-index",d)).andExpect(status().isOk()).andExpect(jsonPath("$.totalImages").value(2)).andExpect(jsonPath("$.indexedImages").value(1));
   indexes.enqueue(d); STATUS.set(503);
   indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(d).status()).isEqualTo("FAILED");
   assertThat(indexes.status(d).indexedImages()).isEqualTo(1);
   STATUS.set(200); RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS));
   indexes.enqueue(d); indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(d).status()).isEqualTo("COMPLETED");
   assertThat(indexes.status(d).indexedImages()).isEqualTo(2);
   assertThat(REQUEST.get()).contains("dataset_key",key,"samples/a-file-1.jpg");
   assertThat(CALLS.get()).isEqualTo(2);
   indexes.enqueue(d); assertThat(indexes.claim()).isEmpty();
   mvc.perform(get("/api/datasets/999999/search-index")).andExpect(status().isNotFound());
  } finally {
   java.nio.file.Files.deleteIfExists(file); java.nio.file.Files.deleteIfExists(file.getParent()); java.nio.file.Files.deleteIfExists(file.getParent().getParent());
  }
 }
 @Test void searchIndexKeepsOneClaimAcrossBatchesAndYieldsToWaitingLabelJob() throws Exception {
  int images=com.example.demo.nuscenes.service.DatasetSearchIndexService.BATCH_SIZE*2+6;
  long d=dataset("uploaded-batches"); scene(d,"a","A",new double[images]);
  String key=java.util.UUID.randomUUID().toString();
  jdbc.sql("UPDATE dataset SET storage_key='uploads',root_relative_path=:k WHERE id=:d").param("k",key).param("d",d).update();
  jdbc.sql("DELETE FROM image_embedding WHERE dataset_id=:d").param("d",d).update();
  var root=storage.uploads().resolve("datasets").resolve(key);
  for(int i=0;i<images;i++) {
   var file=root.resolve("samples/a-file-"+i+".jpg");
   java.nio.file.Files.createDirectories(file.getParent());java.nio.file.Files.writeString(file,"AI is stubbed");
  }
  RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS));
  try {
   indexes.enqueue(d);
   var activeIndex=indexes.claim().orElseThrow();
   // A label arrives after the index claim. Finish one batch, then yield the GPU.
   jdbc.sql("""
    INSERT INTO auto_label_job(dataset_id,request_key,target_type,requested_targets,model_version,config_name,model_config,mapping_name,class_names,status)
    VALUES(:d,'index-yield','SCENE',jsonb_build_array('a'),'v','c','{}','8class','["car"]','PENDING')""").param("d",d).update();
   indexes.process(activeIndex);
   assertThat(indexes.status(d).status()).isEqualTo("PENDING");
   assertThat(indexes.status(d).indexedImages()).isEqualTo(com.example.demo.nuscenes.service.DatasetSearchIndexService.BATCH_SIZE);
   assertThat(indexes.claim()).isEmpty();
   // Without a waiting label job, one claim runs every remaining batch to completion.
   jdbc.sql("DELETE FROM auto_label_job WHERE dataset_id=:d").param("d",d).update();
   indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(d).status()).isEqualTo("COMPLETED");
   assertThat(indexes.status(d).indexedImages()).isEqualTo(images);
   if(batched()) {
    // C2: one AI call per batch of 64, not one per image.
    assertThat(CALLS.get()).isEqualTo(3);
    assertThat(BATCH_SIZES).containsExactly(64,64,6);
   } else assertThat(CALLS.get()).isEqualTo(images);
   assertThat(indexes.claim()).isEmpty();
  } finally {
   for(int i=0;i<images;i++) java.nio.file.Files.deleteIfExists(root.resolve("samples/a-file-"+i+".jpg"));
   java.nio.file.Files.deleteIfExists(root.resolve("samples")); java.nio.file.Files.deleteIfExists(root);
  }
 }
 private record Uploaded(long dataset,java.nio.file.Path root,int images) {}
 private Uploaded uploadedImages(String version,int images) throws Exception {
  long d=dataset(version); scene(d,"a","A",new double[images]);
  String key=java.util.UUID.randomUUID().toString();
  jdbc.sql("UPDATE dataset SET storage_key='uploads',root_relative_path=:k WHERE id=:d").param("k",key).param("d",d).update();
  jdbc.sql("DELETE FROM image_embedding WHERE dataset_id=:d").param("d",d).update();
  var root=storage.uploads().resolve("datasets").resolve(key);
  for(int i=0;i<images;i++) {
   var file=root.resolve("samples/a-file-"+i+".jpg");
   java.nio.file.Files.createDirectories(file.getParent());java.nio.file.Files.writeString(file,"AI is stubbed");
  }
  return new Uploaded(d,root,images);
 }
 private void remove(Uploaded u) throws Exception {
  for(int i=0;i<u.images();i++) java.nio.file.Files.deleteIfExists(u.root().resolve("samples/a-file-"+i+".jpg"));
  java.nio.file.Files.deleteIfExists(u.root().resolve("samples")); java.nio.file.Files.deleteIfExists(u.root());
 }
 @Test void batchPendingSnapshotNeverOverwritesAConcurrentStoredVector() {
  long d=dataset("pending-race-batch"); scene(d,"a","A",.5);
  jdbc.sql("UPDATE dataset SET storage_key='nuscenes' WHERE id=:d").param("d",d).update();
  long id=jdbc.sql("SELECT id FROM sample_data WHERE dataset_id=:d").param("d",d).query(Long.class).single();
  var source=imageRepository.source(id).orElseThrow();
  // Same stale-snapshot race as embedPending, through the C2 batch call.
  assertThat(imageEmbeddings.embedBatch(java.util.List.of(id),java.util.Map.of(id,source))).extracting("status").containsExactly("SKIPPED");
  assertThat(BATCH_SIZES).containsExactly(1);
  assertThat(jdbc.sql("SELECT embedding <=> CAST(:v AS vector) FROM image_embedding WHERE dataset_id=:d").param("v",vector(.5)).param("d",d).query(Double.class).single()).isCloseTo(0,within(1e-6));
 }
 @Test void batchIndexStoresGoodImagesAndFailsOnPerImageError() throws Exception {
  Assumptions.assumeTrue(batched(),"C2 batch path only");
  var u=uploadedImages("uploaded-batch-error",5);
  try {
   BATCH_ERROR_PATH.set("samples/a-file-2.jpg");
   indexes.enqueue(u.dataset()); indexes.process(indexes.claim().orElseThrow());
   // Same outcome as the per-image path: the index fails, but the other four images are already stored.
   assertThat(indexes.status(u.dataset()).status()).isEqualTo("FAILED");
   assertThat(indexes.status(u.dataset()).indexedImages()).isEqualTo(4);
   assertThat(CALLS.get()).isEqualTo(1);
   BATCH_ERROR_PATH.set(null);
   indexes.enqueue(u.dataset()); indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(u.dataset()).status()).isEqualTo("COMPLETED");
   assertThat(BATCH_SIZES).containsExactly(5,1); // the retry sends only the missing image
  } finally { remove(u); }
 }
 @Test void batchIndexFallsBackToSingleCallsOnOlderAiServer() throws Exception {
  Assumptions.assumeTrue(batched(),"C2 batch path only");
  var u=uploadedImages("uploaded-batch-fallback",3);
  try {
   BATCH_ROUTE.set(404); RESPONSE.set(aiResponse().replace("clip-text-tokenizer",PREPROCESS));
   indexes.enqueue(u.dataset()); indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(u.dataset()).status()).isEqualTo("COMPLETED");
   assertThat(indexes.status(u.dataset()).indexedImages()).isEqualTo(3);
   assertThat(CALLS.get()).isEqualTo(1+3); // one refused batch call, then /embedding/image per image
   assertThat(REQUEST.get()).contains("image_path","samples/a-file-2.jpg");
  } finally { remove(u); }
 }
 @Test void batchIndexFailsWhenTheBatchCallFails() throws Exception {
  Assumptions.assumeTrue(batched(),"C2 batch path only");
  var u=uploadedImages("uploaded-batch-mismatch",2);
  try {
   BATCH_ROUTE.set(500);
   indexes.enqueue(u.dataset()); indexes.process(indexes.claim().orElseThrow());
   assertThat(indexes.status(u.dataset()).status()).isEqualTo("FAILED");
   assertThat(indexes.status(u.dataset()).indexedImages()).isZero();
  } finally { remove(u); }
 }
 @Test void unavailableAiReturnsServiceUnavailable() throws Exception {
  int unused;
  try(var socket=new java.net.ServerSocket(0)) { unused=socket.getLocalPort(); }
  var timeout=java.time.Duration.ofMillis(200);
  var client=new com.example.demo.nuscenes.client.TextEmbeddingClient("http://127.0.0.1:"+unused,timeout,timeout,timeout,timeout);
  assertThatThrownBy(()->client.embed("road")).isInstanceOfSatisfying(org.springframework.web.server.ResponseStatusException.class,e->assertThat(e.getStatusCode().value()).isEqualTo(503));
 }
 @Test void realHttpDtoAndSceneAggregation() throws Exception {
  long d=dataset("ranking");
  scene(d,"a","A",1,.2,.1); scene(d,"b","B",.8,.8,.8); scene(d,"c","C",.7,.7); scene(d,"empty","Empty");
  image(d,"c",10,1,true,"other-model",PREPROCESS);
  image(d,"c",11,1,true,MODEL,"other-preprocess");
  image(d,"b",12,.99,false,MODEL,PREPROCESS);
  mvc.perform(get("/api/search/scenes").param("q"," rainy night road ").param("datasetId",String.valueOf(d)).param("k","1"))
    .andExpect(status().isOk()).andExpect(jsonPath("$.query").value("rainy night road"))
    .andExpect(jsonPath("$.scenes.length()").value(1)).andExpect(jsonPath("$.scenes[0].sceneName").value("B"))
    .andExpect(jsonPath("$.scenes[0].matchedImages").value(3)).andExpect(jsonPath("$.scenes[0].contributingImages").value(3))
    .andExpect(jsonPath("$.scenes[0].score").value(org.hamcrest.Matchers.closeTo(.8,1e-6)))
    .andExpect(jsonPath("$.scenes[0].matchScore").value(100))  // above the calibrated upper anchor
    .andExpect(jsonPath("$.scenes[0].contentUrl").exists());
  assertThat(REQUEST.get()).isEqualTo("POST {\"text\":\"rainy night road\"}");
  mvc.perform(get("/api/search/scenes").param("q","road").param("datasetId",String.valueOf(d)).param("aggregation","MAX"))
    .andExpect(status().isOk()).andExpect(jsonPath("$.scenes.length()").value(3))
    .andExpect(jsonPath("$.scenes[0].sceneName").value("A")).andExpect(jsonPath("$.scenes[0].score").value(1.0))
    .andExpect(jsonPath("$.scenes[0].contributingImages").value(1));
  mvc.perform(get("/api/search/scenes").param("q","road").param("datasetId",String.valueOf(d)).param("aggregation","average"))
    .andExpect(status().isOk()).andExpect(jsonPath("$.scenes[0].sceneName").value("B"));
  mvc.perform(get("/api/search/scenes").param("q","road").param("datasetId",String.valueOf(d)).param("imageTopK","2"))
    .andExpect(status().isOk()).andExpect(jsonPath("$.scenes[0].contributingImages").value(2));
  mvc.perform(get("/api/search/scenes").param("q","road").param("datasetId",String.valueOf(d)).param("keyframesOnly","false"))
    .andExpect(status().isOk()).andExpect(jsonPath("$.scenes[0].matchedImages").value(4));
 }
 @Test void datasetScopeAndIdenticalTokensStaySeparate() throws Exception {
  long first=dataset("one"), second=dataset("two");
  scene(first,"a","First",.6); scene(second,"a","Second",.95);
  mvc.perform(get("/api/search/scenes").param("q","road"))
    .andExpect(status().isOk()).andExpect(jsonPath("$.scenes.length()").value(2)).andExpect(jsonPath("$.scenes[0].sceneName").value("Second"));
  mvc.perform(get("/api/search/scenes").param("q","road").param("datasetId",String.valueOf(first)))
    .andExpect(status().isOk()).andExpect(jsonPath("$.scenes.length()").value(1)).andExpect(jsonPath("$.scenes[0].sceneName").value("First"));
 }
 @Test void invalidInputsNeverCallAi() throws Exception {
  mvc.perform(get("/api/search/scenes").param("q","   ")).andExpect(status().isBadRequest());
  for(String query:new String[]{"q=road&k=0","q=road&k=101","q=road&datasetId=-1","q=road&imageTopK=0","q=road&aggregation=unknown"}) {
   mvc.perform(get("/api/search/scenes?"+query)).andExpect(status().isBadRequest());
  }
  assertThat(CALLS.get()).isZero();
 }
 @Test void invalidUpstreamAndHttpFailureAreRejected() throws Exception {
  for(String body:new String[]{"{}", aiResponse().replace("768","767"), aiResponse().replace(MODEL,"wrong-model"), aiResponse().replace(vector(1),"[1,0]"), aiResponse().replace(vector(1),vector(0).replace("1.0","2.0")), "not json"}) {
   RESPONSE.set(body);
   mvc.perform(get("/api/search/scenes").param("q","road")).andExpect(status().isBadGateway());
  }
  STATUS.set(503); RESPONSE.set("{\"detail\":\"not ready\"}");
  mvc.perform(get("/api/search/scenes").param("q","road")).andExpect(status().isBadGateway());
 }
}

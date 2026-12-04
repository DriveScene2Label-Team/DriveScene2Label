package com.example.demo;

import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.zip.*;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.context.*;
import org.springframework.test.web.servlet.MockMvc;
import tools.jackson.databind.ObjectMapper;
import static org.assertj.core.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties={"auto-label.worker.enabled=false","recording.worker.enabled=false","nuscenes.import.enabled=false","uploads.max-expanded-bytes=1048576",
 "spring.datasource.url=${TEST_DB_URL:jdbc:postgresql://localhost:55432/drivescene_test}",
 "spring.datasource.username=${TEST_DB_USERNAME:drivescene}","spring.datasource.password=${TEST_DB_PASSWORD:}"})
@AutoConfigureMockMvc
@org.junit.jupiter.api.extension.ExtendWith(org.springframework.boot.test.system.OutputCaptureExtension.class)
@org.springframework.transaction.annotation.Transactional
class DatasetUploadTests {
 static final Path ROOT=tempRoot();
 static Path tempRoot() { try { return Files.createTempDirectory("dataset-upload-test-"); } catch(IOException e) { throw new UncheckedIOException(e); } }
 static final com.sun.net.httpserver.HttpServer cameraServer=cameraServer();
 static com.sun.net.httpserver.HttpServer cameraServer() {
  try {
   var server=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",0),0);
   server.start();return server;
  }catch(IOException error) {throw new UncheckedIOException(error);}
 }
 @DynamicPropertySource static void properties(DynamicPropertyRegistry registry) {
  registry.add("uploads.root",ROOT::toString);
  registry.add("camera-ingest.url",()->"http://127.0.0.1:"+cameraServer.getAddress().getPort());
  registry.add("camera-ingest.token",()->"camera-contract-test");
  registry.add("camera-ingest.poll-interval",()->"1ms");
 }
 @Autowired MockMvc mvc;
 @Autowired JdbcClient jdbc;
 @Autowired com.example.demo.nuscenes.service.CatalogFrameLabels frameLabels;
 @Autowired com.example.demo.nuscenes.service.UploadUsage frameOwners;
 @Autowired ObjectMapper json;
 @Autowired com.example.demo.nuscenes.service.ChunkedDatasetUploadService chunks;
 @Autowired com.example.demo.nuscenes.service.DatasetUploadService uploads;
 @Autowired com.example.demo.nuscenes.service.DatasetDeletion deletion;
 @AfterAll static void files() throws IOException { cameraServer.stop(0);try(var paths=Files.walk(ROOT)) { for(Path path:paths.sorted(Comparator.reverseOrder()).toList()) Files.delete(path); } }
 byte[] zip(Map<String,byte[]> entries) throws IOException {
  var bytes=new ByteArrayOutputStream();
  try(var zip=new ZipOutputStream(bytes)) { for(var entry:entries.entrySet()) { zip.putNextEntry(new ZipEntry(entry.getKey()));zip.write(entry.getValue());zip.closeEntry(); } }
  return bytes.toByteArray();
 }
 Map<String,byte[]> fixture() throws Exception {
  var entries=new LinkedHashMap<String,byte[]>();
  Path metadata=Path.of(getClass().getResource("/nuscenes/v1.0-mini").toURI());
  try(var paths=Files.list(metadata)) { for(Path path:paths.toList()) entries.put("v1.0-mini/"+path.getFileName(),Files.readAllBytes(path)); }
  for(String table:List.of("sample_data","map")) for(var row:json.readTree(entries.get("v1.0-mini/"+table+".json"))) entries.put(row.path("filename").asText(),"synthetic-media".getBytes());
  return entries;
 }
 byte[] tgz(Map<String,byte[]> entries) throws IOException {
  var bytes=new ByteArrayOutputStream();
  try(var gzip=new GZIPOutputStream(bytes);var tar=new org.apache.commons.compress.archivers.tar.TarArchiveOutputStream(gzip)) {
   for(var item:entries.entrySet()) {
    var entry=new org.apache.commons.compress.archivers.tar.TarArchiveEntry("./"+item.getKey());entry.setSize(item.getValue().length);
    tar.putArchiveEntry(entry);tar.write(item.getValue());tar.closeArchiveEntry();
   }
  }
  return bytes.toByteArray();
 }
 @Test void tgzUploadAndChunkRetryPreserveOriginalFormat() throws Exception {
  byte[] archive=tgz(fixture());
  for(String filename:List.of("mini.tgz","mini.tar.gz")) {
   var session=chunks.create(filename,archive.length);
   chunks.part(session.id(),0,new ByteArrayInputStream(archive));chunks.complete(session.id());
   chunks.process(chunks.claim().orElseThrow());
   var done=chunks.status(session.id());assertThat(done.status()).isEqualTo("COMPLETED");assertThat(done.sceneCount()).isEqualTo(1);
   mvc.perform(get("/api/datasets/library")).andExpect(status().isOk())
    .andExpect(jsonPath("$[?(@.id == "+done.datasetId()+")].name").value(org.hamcrest.Matchers.hasItem(filename)))
    .andExpect(jsonPath("$[?(@.id == "+done.datasetId()+")].hasCamera").value(org.hamcrest.Matchers.hasItem(true)))
    .andExpect(jsonPath("$[?(@.id == "+done.datasetId()+")].thumbnailUrl").value(org.hamcrest.Matchers.hasItem(org.hamcrest.Matchers.matchesPattern("/api/sensor-files/[0-9]+/content"))))
    .andExpect(jsonPath("$[?(@.id == "+done.datasetId()+")].fileCount").value(org.hamcrest.Matchers.hasItem(
      jdbc.sql("SELECT count(*) FROM sample_data WHERE dataset_id=:id").param("id",done.datasetId()).query(Integer.class).single())));
   mvc.perform(get("/api/dataset-uploads/{id}/original",done.datasetId())).andExpect(status().isOk())
    .andExpect(header().string("Content-Disposition","attachment; filename=\"dataset-"+done.datasetId()+".tar.gz\""))
    .andExpect(content().bytes(archive));
  }
 }
 @Test void deletingOnlySelectedSceneThenDatasetReleasesUsedBytes() throws Exception {
  byte[] archive=zip(fixture());
  var file=new MockMultipartFile("file","team.zip","application/zip",archive);
  long id=json.readTree(mvc.perform(multipart("/api/dataset-uploads").file(file)).andExpect(status().isCreated())
    .andReturn().getResponse().getContentAsString()).path("datasetId").asLong();
  long other=json.readTree(mvc.perform(multipart("/api/dataset-uploads").file(file)).andExpect(status().isCreated())
    .andReturn().getResponse().getContentAsString()).path("datasetId").asLong();
  long scene=jdbc.sql("SELECT id FROM scene WHERE dataset_id=:id").param("id",id).query(Long.class).single();
  mvc.perform(get("/api/me/storage")).andExpect(jsonPath("$.usedBytes").value(2*archive.length));
  mvc.perform(delete("/api/datasets/{id}/scenes/{s}",other,scene)).andExpect(status().isNotFound());
  mvc.perform(delete("/api/datasets/{id}/scenes/{s}",id,scene)).andExpect(status().isNoContent());
  mvc.perform(get("/api/datasets/{id}/stats",id)).andExpect(jsonPath("$.scenes").value(0)).andExpect(jsonPath("$.gtBoxes").value(0));
  mvc.perform(delete("/api/datasets/{id}",id)).andExpect(status().isNoContent());
  mvc.perform(get("/api/me/storage")).andExpect(jsonPath("$.usedBytes").value(archive.length));
  mvc.perform(get("/api/datasets/{id}/stats",other)).andExpect(jsonPath("$.scenes").value(1));
 }
 @Test void deferredRemovalHidesDatasetAndDirectSceneBeforePurge() throws Exception {
  var file=new MockMultipartFile("file","hide.zip","application/zip",zip(fixture()));
  long id=json.readTree(mvc.perform(multipart("/api/dataset-uploads").file(file)).andExpect(status().isCreated())
    .andReturn().getResponse().getContentAsString()).path("datasetId").asLong();
  long scene=jdbc.sql("SELECT id FROM scene WHERE dataset_id=:id").param("id",id).query(Long.class).single();
  jdbc.sql("UPDATE dataset_search_index SET status='RUNNING' WHERE dataset_id=:id").param("id",id).update();
  mvc.perform(delete("/api/datasets/{id}?defer=true",id)).andExpect(status().isAccepted());
  mvc.perform(delete("/api/datasets/{id}?defer=true",id)).andExpect(status().isAccepted());
  mvc.perform(get("/api/datasets/library")).andExpect(jsonPath("$[?(@.id == "+id+")]").isEmpty());
  mvc.perform(get("/api/datasets/{id}/scenes",id)).andExpect(status().isNotFound());
  mvc.perform(get("/api/scenes/{id}",scene)).andExpect(status().isNotFound());
  assertThat(deletion.purgeNext()).isFalse();
  jdbc.sql("UPDATE dataset_search_index SET status='COMPLETED' WHERE dataset_id=:id").param("id",id).update();
  assertThat(deletion.purgeNext()).isTrue();
  assertThat(jdbc.sql("SELECT count(*) FROM dataset WHERE id=:id").param("id",id).query(Integer.class).single()).isZero();
 }
 @Test void camvidAndKittiRegisterOriginalFilesAndRejectUnpairedMask() throws Exception {
  var bytes=new ByteArrayOutputStream();
  var raster=new java.awt.image.BufferedImage(8,6,java.awt.image.BufferedImage.TYPE_BYTE_GRAY);
  javax.imageio.ImageIO.write(raster,"PNG",bytes);
  byte[] png=bytes.toByteArray();
  for(boolean masks:List.of(true,false)) {
   var archive=masks?Map.of("CamVid/train/a.png",png,"CamVid/trainannot/a.png",png)
     :Map.of("training/image_2/a.png",png,"training/calib/a.txt","P2: 1".getBytes(),"training/label_2/a.txt","Car".getBytes());
   var data=uploads.upload(new MockMultipartFile("file","frames.zip","application/zip",zip(archive)));
   long id=data.datasetId();
   long frame=jdbc.sql("SELECT id FROM camera_catalog_frame WHERE dataset_id=:d").param("d",id).query(Long.class).single();
   String base="/api/datasets/"+id+"/camera-frames";
   mvc.perform(get(base)).andExpect(jsonPath("$[0].hasMask").value(masks)).andExpect(jsonPath("$[0].hasBoxes").value(!masks));
   mvc.perform(get(base+"/"+frame+"/image")).andExpect(content().bytes(png));
   mvc.perform(get(base+"/"+frame+(masks?"/overlay":"/boxes"))).andExpect(status().isOk());
   mvc.perform(get("/api/datasets/{id}/search-index",id)).andExpect(jsonPath("$.status").value("PENDING"))
     .andExpect(jsonPath("$.totalImages").value(1)).andExpect(jsonPath("$.indexedImages").value(0));
  }
  assertThatThrownBy(()->uploads.upload(new MockMultipartFile("file","bad.zip","application/zip",zip(Map.of("train/a.png",png,"trainannot/b.png",png)))))
    .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
 }
 @Test void infersPhotosSchemasAndOnlyAsksAboutAmbiguousLabels() throws Exception {
  var bytes = new ByteArrayOutputStream();
  javax.imageio.ImageIO.write(new java.awt.image.BufferedImage(8,6,java.awt.image.BufferedImage.TYPE_INT_RGB),"JPEG",bytes);
  var entries = Map.of("front/a.jpg",bytes.toByteArray(),"rear/a.jpg",bytes.toByteArray(),
      "labels.json","{\"images\":[{\"id\":7,\"file_name\":\"front/a.jpg\"}],\"annotations\":[{\"image_id\":7,\"bbox\":[1,2,3,4]},{\"filename\":\"a.jpg\"}]}".getBytes(),
      "frames.csv","name,index,visible\r\nfront,2,true\r\n".getBytes());
  var archive = zip(entries);
  var session = chunks.create("new-layout.zip",archive.length);
  chunks.part(session.id(),0,new ByteArrayInputStream(archive));
  chunks.complete(session.id());
  chunks.process(chunks.claim().orElseThrow());
  var done = chunks.status(session.id());
  assertThat(done.version()).isEqualTo("inferred-files");
  String base = "/api/datasets/"+done.datasetId()+"/schema";
  var page = json.readTree(mvc.perform(get(base)).andExpect(jsonPath("$.pending").value(1))
      .andExpect(jsonPath("$.entries[0].location").value("row 2")).andReturn().getResponse().getContentAsString());
  long ambiguous = page.path("entries").get(0).path("id").asLong();
  mvc.perform(get(base+"?review=false"))
      .andExpect(jsonPath("$.entries[?(@.image == 'front/a.jpg')].kind").value(org.hamcrest.Matchers.hasItem("label")))
      .andExpect(jsonPath("$.entries[?(@.kind == 'table')].schema.columns.index[0]").value(org.hamcrest.Matchers.hasItem("integer")));
  mvc.perform(put(base+"/"+ambiguous).contentType("application/json").content("{\"image\":\"rear/a.jpg\"}"))
      .andExpect(status().isNoContent());
  mvc.perform(get(base)).andExpect(jsonPath("$.pending").value(0));
  mvc.perform(get("/api/dataset-uploads/{id}/original",done.datasetId())).andExpect(content().bytes(archive));
 }
 @Test void singlePngZipRegistersAFrameAndQueuesLabelingWithoutCalibration() throws Exception {
  var image = new ByteArrayOutputStream();
  javax.imageio.ImageIO.write(new java.awt.image.BufferedImage(16,12,java.awt.image.BufferedImage.TYPE_INT_RGB),"PNG",image);
  var archive = zip(Map.of("photos/road.png",image.toByteArray()));
  var session = chunks.create("one-photo.zip",archive.length);
  chunks.part(session.id(),0,new ByteArrayInputStream(archive));
  chunks.complete(session.id());
  chunks.process(chunks.claim().orElseThrow());
  var done = chunks.status(session.id());
  assertThat(done.status()).isEqualTo("COMPLETED");
  long dataset = done.datasetId();
  String frames = "/api/datasets/"+dataset+"/camera-frames";
  var catalog = json.readTree(mvc.perform(get(frames)).andExpect(status().isOk())
      .andExpect(jsonPath("$.length()").value(1)).andExpect(jsonPath("$[0].imagePath").value("photos/road.png"))
      .andReturn().getResponse().getContentAsString());
  long frame = catalog.get(0).path("id").asLong();
  mvc.perform(get(frames+"/"+frame+"/image")).andExpect(content().contentType("image/png"))
      .andExpect(content().bytes(image.toByteArray()));
  assertThat(frameLabels.enqueuePhotos(dataset,List.of(frame),"local")).hasSize(1);
  var work = frameLabels.claim().orElseThrow();
  assertThat(work.frameId()).isEqualTo(frame);
  assertThat(work.imagePath()).isEqualTo("photos/road.png");
  assertThat(work.lidarPath()).isNull();
  assertThat(work.calibrationPath()).isNull();
 }
 @Test void nativePredictionIsScopedToItsUploaderAndOnlyClaimsOneJobPerFrame() throws Exception {
  var png=new ByteArrayOutputStream();
  javax.imageio.ImageIO.write(new java.awt.image.BufferedImage(8,6,java.awt.image.BufferedImage.TYPE_BYTE_GRAY),"PNG",png);
  var zip=zip(Map.of("train/drive_0001.png",png.toByteArray(),"trainannot/drive_0001.png",png.toByteArray(),
      "train/drive_0002.png",png.toByteArray(),"trainannot/drive_0002.png",png.toByteArray()));
  var upload=frameOwners.reserve("test-owner","camvid.zip",zip.length,true);
  var data=uploads.upload(new MockMultipartFile("file","camvid.zip","application/zip",zip),upload.toString());
  frameOwners.finishDirect(upload,data.datasetId());
  long frame=jdbc.sql("SELECT min(id) FROM camera_catalog_frame WHERE dataset_id=:d").param("d",data.datasetId()).query(Long.class).single();
  assertThat(frameLabels.sceneState(data.datasetId(),frame,"test-owner").total()).isOne();
  assertThatThrownBy(()->frameLabels.enqueuePhotos(data.datasetId(),java.util.List.of(frame,Long.MAX_VALUE),"test-owner"))
      .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
  assertThat(frameLabels.state(data.datasetId(),frame,"test-owner").status()).isEqualTo("IDLE");
  assertThatThrownBy(()->frameLabels.enqueuePhotos(data.datasetId(),java.util.List.of(frame),"other"))
      .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
  assertThat(frameLabels.enqueuePhotos(data.datasetId(),java.util.List.of(frame,frame),"test-owner")).hasSize(1);
  mvc.perform(get("/api/datasets/library")).andExpect(status().isOk())
      .andExpect(jsonPath("$[?(@.id == "+data.datasetId()+")].thumbnailUrl").value(
          org.hamcrest.Matchers.hasItem("/api/datasets/"+data.datasetId()+"/camera-frames/"+frame+"/image")));
  assertThatThrownBy(()->frameLabels.enqueue(data.datasetId(),frame,"other"))
      .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
  assertThat(frameLabels.enqueue(data.datasetId(),frame,"test-owner").status()).isEqualTo("PENDING");
  assertThat(frameLabels.enqueue(data.datasetId(),frame,"test-owner").status()).isEqualTo("PENDING");
  var work=frameLabels.claim().orElseThrow();
  assertThat(work.frameId()).isEqualTo(frame);
  assertThat(frameLabels.claim()).isEmpty();
  frameLabels.finish(work,"COMPLETED",json.readTree("{\"labels\":[]}"),null);
  assertThat(frameLabels.sceneState(data.datasetId(),frame,"test-owner").completed()).isZero();
  assertThat(frameLabels.enqueueScene(data.datasetId(),frame,"test-owner").pending()).isOne();
  assertThat(frameLabels.enqueueScene(data.datasetId(),frame,"test-owner").pending()).isOne();
  frameLabels.finish(frameLabels.claim().orElseThrow(),"COMPLETED",json.readTree("{\"geometryVersion\":2,\"labels\":[]}"),null);
  assertThat(frameLabels.enqueue(data.datasetId(),frame,"test-owner").status()).isEqualTo("COMPLETED");
 }
 @Test void reselectingAFileAfterStagingVolumeLossKeepsItsReservation() throws Exception {
  byte[] archive=zip(fixture());
  var session=chunks.create("resume.zip",archive.length);
  chunks.part(session.id(),0,new ByteArrayInputStream(archive));
  chunks.complete(session.id());
  Files.delete(ROOT.resolve("incoming").resolve(session.id()+".zip"));
  assertThat(chunks.status(session.id()).needsTransfer()).isTrue();
  var recovered=chunks.resume(session.id());
  assertThat(recovered.status()).isEqualTo("RECEIVING");
  assertThat(recovered.receivedBytes()).isZero();
  chunks.part(session.id(),0,new ByteArrayInputStream(archive));
  chunks.complete(session.id());chunks.process(chunks.claim().orElseThrow());
  assertThat(chunks.status(session.id()).status()).isEqualTo("COMPLETED");
 }
 @Test void uploadReservationsEnforceEachAccountsLimit() {
  var accounts=new com.example.demo.nuscenes.service.UploadUsage(jdbc,true,100);
  var one=accounts.reserve("user:one","test.zip",60,false);
  assertThatThrownBy(()->accounts.reserve("user:one","test.zip",41,false))
    .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
  accounts.reserve("user:two","test.zip",100,false);
  assertThat(accounts.usage("user:one").reservedBytes()).isEqualTo(60);
  assertThatThrownBy(()->accounts.checkSession(one,"user:two"))
    .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
 }
 @Test void uploadCatalogMediaAndDownloadOriginal() throws Exception {
  byte[] archive=zip(fixture());
  var large=new MockMultipartFile("file","data.zip","application/zip",archive) {
   @Override public long getSize() { return 600L*1024*1024; }
  };
  var response=mvc.perform(multipart("/api/dataset-uploads").file(large))
   .andExpect(status().isCreated()).andExpect(jsonPath("$.sceneCount").value(1)).andReturn().getResponse().getContentAsString();
  long id=json.readTree(response).path("datasetId").asLong();
  mvc.perform(get("/api/datasets/{id}/scenes",id)).andExpect(status().isOk());
  long file=jdbc.sql("SELECT min(id) FROM sample_data WHERE dataset_id=:id").param("id",id).query(Long.class).single();
  mvc.perform(get("/api/sensor-files/{id}/content",file)).andExpect(status().isOk()).andExpect(content().string("synthetic-media"));
  mvc.perform(get("/api/dataset-uploads/{id}/original",id)).andExpect(status().isOk()).andExpect(content().bytes(archive));
 }
 @Test void traversalMissingFilesAndExpandedLimitLeaveNoDataset() throws Exception {
  long before=jdbc.sql("SELECT count(*) FROM dataset").query(Long.class).single();
  var oversized=new MockMultipartFile("file","large.zip","application/zip",new byte[]{1}) {
   @Override public long getSize() { return 5_000_000_001L; }
  };
  mvc.perform(multipart("/api/dataset-uploads").file(oversized)).andExpect(status().isPayloadTooLarge());
  Files.createDirectories(ROOT.resolve("datasets"));
  long directories;try(var paths=Files.list(ROOT.resolve("datasets"))) { directories=paths.count(); }
  mvc.perform(multipart("/api/dataset-uploads").file(new MockMultipartFile("file","bad.zip","application/zip",zip(Map.of("../escaped",new byte[]{1})))))
   .andExpect(status().isBadRequest());
  assertThat(Files.exists(ROOT.resolve("datasets/escaped"))).isFalse();
  var incomplete=fixture(); incomplete.keySet().removeIf(key->key.startsWith("samples/"));
  mvc.perform(multipart("/api/dataset-uploads").file(new MockMultipartFile("file","missing.zip","application/zip",zip(incomplete))))
   .andExpect(status().isBadRequest());
  mvc.perform(multipart("/api/dataset-uploads").file(new MockMultipartFile("file","large.zip","application/zip",zip(Map.of("large.bin",new byte[1048577])))))
   .andExpect(status().isPayloadTooLarge());
  assertThat(jdbc.sql("SELECT count(*) FROM dataset").query(Long.class).single()).isEqualTo(before);
  try(var paths=Files.list(ROOT.resolve("datasets"))) { assertThat(paths.count()).isEqualTo(directories); }
 }
 @Test void chunkedUploadRetriesAndCompletesWithoutDuplicatingDataset(org.springframework.boot.test.system.CapturedOutput output) throws Exception {
  byte[] archive=zip(fixture());
  String created=mvc.perform(post("/api/dataset-uploads/sessions").contentType("application/json").content(json.writeValueAsString(Map.of("filename","mini.zip","sizeBytes",archive.length))))
   .andExpect(status().isCreated()).andExpect(header().exists("X-Request-ID")).andReturn().getResponse().getContentAsString();
  UUID id=UUID.fromString(json.readTree(created).path("id").asString());String path="/api/dataset-uploads/sessions/"+id;
  mvc.perform(post(path+"/complete")).andExpect(status().isConflict());
  for(int retry=0;retry<2;retry++) mvc.perform(post(path+"/parts").param("offset","0").contentType("application/octet-stream").content(archive)).andExpect(status().isOk()).andExpect(jsonPath("$.receivedBytes").value(archive.length));
  var changed=archive.clone();changed[0]^=1;
  mvc.perform(post(path+"/parts").param("offset","0").contentType("application/octet-stream").content(changed)).andExpect(status().isConflict());
  for(int retry=0;retry<2;retry++) mvc.perform(post(path+"/complete")).andExpect(status().isAccepted()).andExpect(jsonPath("$.status").value("QUEUED"));
  chunks.process(chunks.claim().orElseThrow());
  var done=chunks.status(id);assertThat(done.status()).isEqualTo("COMPLETED");assertThat(done.sceneCount()).isEqualTo(1);
  mvc.perform(get("/api/dataset-uploads/{id}/original",done.datasetId())).andExpect(content().bytes(archive));
  var replay=uploads.upload(new MockMultipartFile("file","mini.zip","application/zip",archive),id.toString());
  assertThat(replay.datasetId()).isEqualTo(done.datasetId());
  assertThat(chunks.claim()).isEmpty();
  mvc.perform(post(path+"/metrics").contentType("application/json").content("{\"transferMs\":120,\"processingMs\":80,\"totalMs\":200,\"sentBytes\":"+archive.length+",\"resumedBytes\":0,\"outcome\":\"completed\"}"))
   .andExpect(status().isNoContent());
  assertThat(output.getAll()).contains("[HTTP] request=", "db_lock_ms=", "file_ms=", "db_update_ms=", "transaction_ms=", "[UPLOAD_CLIENT] upload="+id,
   "Dataset upload id="+id+" stage=STORING_ORIGINAL event=completed", "Dataset upload id="+id+" stage=IMPORTING_METADATA event=completed");
  mvc.perform(post(path+"/metrics").contentType("application/json").content("{\"transferMs\":-1,\"outcome\":\"completed\"}"))
   .andExpect(status().isBadRequest());
 }
 @Test void chunkSizeOrderAndResumeOffsetAreEnforced() throws Exception {
  int size=com.example.demo.nuscenes.service.ChunkedDatasetUploadService.CHUNK_BYTES;
  var session=chunks.create("large.zip",size+3L);
  assertThatThrownBy(()->chunks.part(session.id(),size,new ByteArrayInputStream(new byte[3]))).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
  chunks.part(session.id(),0,new ByteArrayInputStream(new byte[size]));
  assertThat(chunks.status(session.id()).receivedBytes()).isEqualTo(size);
  assertThatThrownBy(()->chunks.part(session.id(),size,new ByteArrayInputStream(new byte[4]))).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
  chunks.part(session.id(),size,new ByteArrayInputStream(new byte[3]));
  assertThat(chunks.status(session.id()).receivedBytes()).isEqualTo(size+3L);
 }
 @Test void rawCameraUploadRetriesSameWorkerJobAndQueuesOnlyAfterImport() throws Exception {
  byte[] source=zip(Map.of("rig.json","{}".getBytes(),"images/CAM_FRONT/100.jpg",new byte[]{1,2}));
  var metadata=fixture();metadata.put("ingest.json","{\"input_kind\":\"camera_only\"}".getBytes());
  byte[] converted=zip(metadata);
  var failed=new java.util.concurrent.atomic.AtomicBoolean(true);
  var attempts=new java.util.concurrent.CopyOnWriteArrayList<String>();
  var polls=new java.util.concurrent.atomic.AtomicInteger();
  cameraServer.createContext("/jobs/",exchange->{
   try(exchange) {
    String path=exchange.getRequestURI().getPath();byte[] reply;int code=200;
    if(!"Bearer camera-contract-test".equals(exchange.getRequestHeaders().getFirst("Authorization"))) { code=401;reply=new byte[0]; }
    else if(exchange.getRequestMethod().equals("PUT")) {
     attempts.add(path);
     if(!"application/octet-stream".equals(exchange.getRequestHeaders().getFirst("Content-Type")) ||
       !Arrays.equals(source,exchange.getRequestBody().readAllBytes()))code=400;
     reply="{}".getBytes();
    } else if(path.endsWith("/archive"))reply=converted;
    else if(failed.get()) {code=503;reply=new byte[0];}
    else reply=(polls.getAndIncrement()==0?
      "{\"state\":\"running\"}":"{\"state\":\"completed\"}").getBytes();
    exchange.sendResponseHeaders(code,reply.length);exchange.getResponseBody().write(reply);
   }
  });
  try {
   var session=chunks.create("camera.zip",source.length);
   chunks.part(session.id(),0,new ByteArrayInputStream(source));chunks.complete(session.id());
   chunks.process(chunks.claim().orElseThrow());
   assertThat(chunks.status(session.id()).status()).isEqualTo("FAILED");
   assertThat(chunks.status(session.id()).errorMessage()).contains("503");
   assertThat(jdbc.sql("SELECT count(*) FROM dataset WHERE root_relative_path=:key").param("key",session.id().toString()).query(Integer.class).single()).isZero();
   failed.set(false);chunks.complete(session.id());chunks.process(chunks.claim().orElseThrow());
   var done=chunks.status(session.id());assertThat(done.status()).isEqualTo("COMPLETED");
   assertThat(attempts).containsExactly("/jobs/"+session.id(),"/jobs/"+session.id());
   var file=new MockMultipartFile("file","camera.zip","application/zip",source);
   assertThat(uploads.upload(file,session.id().toString()).datasetId()).isEqualTo(done.datasetId());
   assertThat(attempts).hasSize(2);
   assertThat(jdbc.sql("SELECT status FROM auto_label_job WHERE dataset_id=:d AND mapping_name='8class'")
     .param("d",done.datasetId()).query(String.class).list()).containsExactly("PENDING");
   assertThat(jdbc.sql("SELECT count(*) FROM auto_label_job_sample WHERE dataset_id=:d")
     .param("d",done.datasetId()).query(Integer.class).single()).isPositive();
   mvc.perform(get("/api/dataset-uploads/{id}/original",done.datasetId())).andExpect(content().bytes(converted));
   var simple=mvc.perform(multipart("/api/dataset-uploads").file(file)).andExpect(status().isCreated()).andReturn().getResponse();
   long second=json.readTree(simple.getContentAsString()).path("datasetId").asLong();
   assertThat(jdbc.sql("SELECT count(*) FROM auto_label_job WHERE dataset_id=:d AND mapping_name='8class'")
     .param("d",second).query(Integer.class).single()).isOne();
  } finally {cameraServer.removeContext("/jobs/");}
 }
 @Test void competingWorkerLeavesInProgressUploadIntact() throws Exception {
  byte[] data=zip(fixture());
  var session=chunks.create("mini.zip",data.length);
  chunks.part(session.id(),0,new ByteArrayInputStream(data));chunks.complete(session.id());
  var work=chunks.claim().orElseThrow();
  var input=ROOT.resolve("incoming").resolve(session.id()+".zip");
  try(var channel=java.nio.channels.FileChannel.open(input,StandardOpenOption.WRITE);var lock=channel.lock()) {
   chunks.process(work);
   assertThat(chunks.status(session.id()).status()).isEqualTo("PROCESSING");
   assertThat(input).exists();
  }
  chunks.process(work);
  assertThat(chunks.status(session.id()).status()).isEqualTo("COMPLETED");
 }
 @Test void claimsLocalUploadBehindForeignSessionAndRecoversCommittedImportWithoutZip() throws Exception {
  byte[] data=zip(fixture());
  var foreign=chunks.create("remote.zip",data.length);
  chunks.part(foreign.id(),0,new ByteArrayInputStream(data));
  var remote=ROOT.resolve("incoming").resolve(foreign.id()+".zip");
  Files.move(remote,ROOT.resolve(foreign.id()+".remote"));
  assertThatThrownBy(()->chunks.part(foreign.id(),0,new ByteArrayInputStream(data)))
    .isInstanceOf(org.springframework.web.server.ResponseStatusException.class).hasMessageContaining("409");
  chunks.complete(foreign.id());
  jdbc.sql("UPDATE dataset_upload_session SET updated_at=now()-interval '5 minutes' WHERE id=:id").param("id",foreign.id()).update();
  var local=chunks.create("local.zip",data.length);
  chunks.part(local.id(),0,new ByteArrayInputStream(data));chunks.complete(local.id());
  var work=chunks.claim().orElseThrow();
  assertThat(work.id()).isEqualTo(local.id());
  assertThat(chunks.status(foreign.id()).status()).isEqualTo("QUEUED");
  uploads.upload(new MockMultipartFile("file","local.zip","application/zip",data),local.id().toString());
  Files.delete(ROOT.resolve("incoming").resolve(local.id()+".zip"));
  jdbc.sql("UPDATE dataset_upload_session SET updated_at=now()-interval '5 minutes' WHERE id=:id").param("id",local.id()).update();
  chunks.process(chunks.claim().orElseThrow());
  assertThat(chunks.status(local.id()).status()).isEqualTo("COMPLETED");
  assertThat(chunks.claim()).isEmpty();
 }
}

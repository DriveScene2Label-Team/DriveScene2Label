package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.storage.DatasetStorage;
import com.example.demo.nuscenes.storage.DatasetArchive;
import com.example.demo.nuscenes.storage.UploadArchiveStore;
import java.io.*;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.channels.OverlappingFileLockException;
import java.nio.file.*;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.server.ResponseStatusException;

@Service
public class ChunkedDatasetUploadService {
 public static final int CHUNK_BYTES=4_000_000;
 public record Status(UUID id,String status,long sizeBytes,long receivedBytes,int chunkBytes,Long datasetId,Integer sceneCount,String errorMessage,boolean workerEnabled,String version,boolean needsTransfer) {}
 private record Imported(String version,int scenes) {}
 public record Row(UUID id,String filename,long sizeBytes,long receivedBytes,String status,UUID executionToken,Long datasetId,String errorMessage) {}
 private record Candidate(UUID id,boolean imported) {}
 private static final String CLAIMABLE="(status='QUEUED' OR (status='PROCESSING' AND updated_at<now()-interval '2 minutes'))";
 private final JdbcClient jdbc; private final DatasetUploadService uploads; private final Path incoming; private final TransactionTemplate tx; private final boolean enabled;
 private final UploadUsage usage;
 private final long maxExpanded,freeHeadroom;
 public ChunkedDatasetUploadService(JdbcClient jdbc,DatasetUploadService uploads,DatasetStorage storage,PlatformTransactionManager manager, UploadUsage usage,
   @Value("${uploads.worker.enabled:true}") boolean enabled,@Value("${uploads.max-expanded-bytes:8589934592}") long maxExpanded,
   @Value("${uploads.free-headroom-bytes:1073741824}") long freeHeadroom) {
  if(maxExpanded<=0 || freeHeadroom<0)throw new IllegalArgumentException("Upload expansion limit must be positive and free headroom nonnegative");
  this.usage=usage;this.maxExpanded=maxExpanded;this.freeHeadroom=freeHeadroom;
  this.jdbc=jdbc;this.uploads=uploads;this.incoming=storage.uploads().resolve("incoming");this.tx=new TransactionTemplate(manager);this.enabled=enabled;
 }
 static boolean hasUploadSpace(long available,long archiveSize,long expandedLimit,long headroom) {
  // The incoming segments and the canonical archive can coexist with the extracted dataset.
  long afterCopies=available-2*archiveSize;
  return afterCopies>=expandedLimit && afterCopies-expandedLimit>=headroom;
 }
 public Status create(String filename,long size) throws IOException { return create(filename,size,"local"); }
 public Status create(String filename,long size,String owner) throws IOException {
  if(filename==null || filename.length()>255 || !DatasetArchive.supported(filename) || size<=0) throw bad("nuScenes ZIP, TGZ 또는 TAR.GZ를 선택해 주세요.");
  if(size>UploadArchiveStore.MAX_ARCHIVE_BYTES) throw new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE,"압축 파일은 5GB 이하만 지원합니다.");
  Files.createDirectories(incoming);
  if(!hasUploadSpace(Files.getFileStore(incoming).getUsableSpace(),size,maxExpanded,freeHeadroom))throw new ResponseStatusException(HttpStatus.INSUFFICIENT_STORAGE,"로컬 서버의 압축 해제·보관 공간이 부족합니다.");
  UUID id=usage.reserve(owner,filename,size,false);
  org.slf4j.LoggerFactory.getLogger(getClass()).info("[UPLOAD_TRANSFER] upload={} event=created bytes={}",id,size);
  return status(id);
 }
 private Row row(UUID id,boolean locked) { return jdbc.sql("SELECT id,filename,size_bytes,received_bytes,status,execution_token,dataset_id,error_message FROM dataset_upload_session WHERE id=:id"+(locked?" FOR UPDATE":"")).param("id",id).query(Row.class).optional().orElseThrow(()->new ResponseStatusException(HttpStatus.NOT_FOUND,"업로드 세션을 찾을 수 없습니다.")); }
 public Status status(UUID id) {
  var r=row(id,false);
  var imported=r.datasetId()==null?null:jdbc.sql("SELECT version,(SELECT count(*)::integer FROM scene WHERE dataset_id=:d) AS scenes FROM dataset WHERE id=:d")
   .param("d",r.datasetId()).query(Imported.class).optional().orElse(null);
  return new Status(r.id(),r.status(),r.sizeBytes(),r.receivedBytes(),CHUNK_BYTES,r.datasetId(),imported==null?null:imported.scenes(),r.errorMessage(),enabled,imported==null?null:imported.version(),needsTransfer(r));
 }
 private boolean needsTransfer(Row r) {
  return r.datasetId()==null && r.receivedBytes()>0 && Set.of("RECEIVING","QUEUED","FAILED").contains(r.status()) && !Files.isRegularFile(file(r.id()));
 }
 // A reselected local file can refill an interrupted staging volume under the original reservation.
 public Status resume(UUID id) {
  tx.executeWithoutResult(transaction->{
   var r=row(id,true);
   if(!needsTransfer(r)) return;
   if(jdbc.sql("SELECT EXISTS(SELECT 1 FROM dataset WHERE storage_key='uploads' AND root_relative_path=:key)").param("key",id.toString()).query(Boolean.class).single()) return;
   if("FAILED".equals(r.status())) usage.checkRetry(id,r.sizeBytes());
   jdbc.sql("UPDATE dataset_upload_session SET status='RECEIVING',received_bytes=0,execution_token=NULL,error_message=NULL,updated_at=now() WHERE id=:id").param("id",id).update();
  });
  return status(id);
 }
 private Path file(UUID id) { return incoming.resolve(id.toString()+".zip"); }
 public Status part(UUID id,long offset,InputStream input) throws IOException {
  long started=System.nanoTime();
  // Bound memory even if a client lies about Content-Length.
  byte[] bytes=input.readNBytes(CHUNK_BYTES+1);
  long receivedAt=System.nanoTime();
  if(bytes.length>CHUNK_BYTES) throw new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE,"전송 조각이 너무 큽니다.");
  long[] parts=new long[3];
  tx.executeWithoutResult(transaction->{
   long lockStarted=System.nanoTime();
   var r=row(id,true);
   parts[0]=System.nanoTime()-lockStarted;
   if(!"RECEIVING".equals(r.status())) throw conflict("이미 파일 검증이 시작되었습니다.");
   if(offset<0 || offset%CHUNK_BYTES!=0 || offset>=r.sizeBytes() || bytes.length!=Math.min(CHUNK_BYTES,r.sizeBytes()-offset)) throw bad("전송 위치 또는 조각 크기가 올바르지 않습니다.");
   if(offset>r.receivedBytes()) throw conflict("앞선 파일 조각부터 전송해 주세요.");
   if(r.receivedBytes()>0 && !Files.isRegularFile(file(id))) throw conflict("앞선 조각을 받은 업로드 서버에서 계속 전송해 주세요.");
   long fileStarted=System.nanoTime();
   try(FileChannel channel=FileChannel.open(file(id),StandardOpenOption.CREATE,StandardOpenOption.READ,StandardOpenOption.WRITE)) {
    channel.position(offset);
    if(offset<r.receivedBytes()) {
     ByteBuffer previous=ByteBuffer.allocate(bytes.length);
     while(previous.hasRemaining() && channel.read(previous)>0) { }
     if(previous.hasRemaining() || !Arrays.equals(previous.array(),bytes)) throw conflict("이미 전송한 조각과 내용이 다릅니다. 같은 파일을 선택해 주세요.");
     return;
    }
    ByteBuffer data=ByteBuffer.wrap(bytes);while(data.hasRemaining()) channel.write(data);channel.force(true);
   } catch(IOException error) { throw new UncheckedIOException(error); }
   finally { parts[1]=System.nanoTime()-fileStarted; }
   long updateStarted=System.nanoTime();
   jdbc.sql("UPDATE dataset_upload_session SET received_bytes=:n,updated_at=now() WHERE id=:id").param("n",offset+bytes.length).param("id",id).update();
   parts[2]=System.nanoTime()-updateStarted;
  });
  long transactionEnded=System.nanoTime();
  var result=status(id);
  org.slf4j.LoggerFactory.getLogger(getClass()).info("[UPLOAD_TRANSFER] request={} upload={} event=part offset={} bytes={} received={} receive_ms={} db_lock_ms={} file_ms={} db_update_ms={} transaction_ms={} status_ms={} total_ms={}",org.slf4j.MDC.get("requestId"),id,offset,bytes.length,result.receivedBytes(),(receivedAt-started)/1_000_000,parts[0]/1_000_000,parts[1]/1_000_000,parts[2]/1_000_000,(transactionEnded-receivedAt)/1_000_000,(System.nanoTime()-transactionEnded)/1_000_000,(System.nanoTime()-started)/1_000_000);
  return result;
 }
 public Status complete(UUID id) {
  tx.executeWithoutResult(transaction->{
   var r=row(id,true);
   if(r.receivedBytes()!=r.sizeBytes()) throw conflict("파일 전송이 아직 완료되지 않았습니다.");
   if("FAILED".equals(r.status())) usage.checkRetry(id,r.sizeBytes());
   if("RECEIVING".equals(r.status()) || "FAILED".equals(r.status())) jdbc.sql("UPDATE dataset_upload_session SET status='QUEUED',error_message=NULL,updated_at=now() WHERE id=:id").param("id",id).update();
  });
  var result=status(id);
  org.slf4j.LoggerFactory.getLogger(getClass()).info("[UPLOAD_TRANSFER] upload={} event=submitted received={} status={}",id,result.receivedBytes(),result.status());
  return result;
 }
 public Optional<Row> claim() {
  return tx.execute(transaction->{
   if(jdbc.sql("SELECT maintenance FROM deployment_control WHERE id=1 FOR SHARE").query(Boolean.class).single()) return Optional.empty();
   // ECS and EKS share the session table, but each writes incoming ZIPs on its own volume.
   var candidates=jdbc.sql("SELECT s.id,EXISTS(SELECT 1 FROM dataset d WHERE d.storage_key='uploads' AND d.root_relative_path=s.id::text) AS imported "
     +"FROM dataset_upload_session s WHERE NOT direct_upload AND "+CLAIMABLE+" ORDER BY updated_at,id").query(Candidate.class).list();
   for(var candidate:candidates) {
    if(!candidate.imported() && !Files.isRegularFile(file(candidate.id()))) continue;
    var claimed=jdbc.sql("UPDATE dataset_upload_session SET status='PROCESSING',execution_token=:t,updated_at=now() WHERE id=("
      +"SELECT id FROM dataset_upload_session WHERE id=:id AND "+CLAIMABLE+" FOR UPDATE SKIP LOCKED)")
      .param("t",UUID.randomUUID()).param("id",candidate.id()).update();
    if(claimed==1) return Optional.of(row(candidate.id(),false));
   }
   return Optional.empty();
  });
 }
 public void process(Row work) {
  org.slf4j.LoggerFactory.getLogger(getClass()).info("[UPLOAD_TRANSFER] upload={} event=processing",work.id());
  try {
   var input=file(work.id());

   DatasetUploadService.Uploaded result;
   if(Files.exists(input)) {
    // A restarted worker may claim a long conversion after the previous heartbeat expired.
    // Both must not clear and re-extract the same dataset directory concurrently.
    try(var channel=FileChannel.open(input,StandardOpenOption.READ,StandardOpenOption.WRITE);var lock=channel.tryLock()) {
     if(lock==null)return;
     result=uploads.upload(new ArchiveFile(input,work.filename(),channel),work.id().toString());
    }catch(OverlappingFileLockException alreadyInProgress) {return;}
   } else {
    // An import already committed before the worker acknowledged its session.
    result=uploads.upload(new ArchiveFile(input,work.filename(),null),work.id().toString());
   }
   int completed=jdbc.sql("UPDATE dataset_upload_session SET status='COMPLETED',dataset_id=:d,updated_at=now() WHERE id=:id AND execution_token=:t AND status='PROCESSING'").param("d",result.datasetId()).param("id",work.id()).param("t",work.executionToken()).update();
   if(completed==1)Files.deleteIfExists(file(work.id()));
  } catch(Exception error) {
   String message=error instanceof ResponseStatusException response?response.getReason():"파일 검증·등록에 실패했습니다. 로컬 서버와 S3 연결을 확인한 뒤 다시 시도해 주세요.";
   org.slf4j.LoggerFactory.getLogger(getClass()).error("Chunked upload import failed id={}",work.id(),error);
   jdbc.sql("UPDATE dataset_upload_session SET status='FAILED',error_message=:e,updated_at=now() WHERE id=:id AND execution_token=:t AND status='PROCESSING'").param("e",message).param("id",work.id()).param("t",work.executionToken()).update();
  }
 }
 public void heartbeat(Row work) { jdbc.sql("UPDATE dataset_upload_session SET updated_at=now() WHERE id=:id AND execution_token=:t AND status='PROCESSING'").param("id",work.id()).param("t",work.executionToken()).update(); }
 private record ArchiveFile(Path path,String originalFilename,FileChannel locked) implements MultipartFile {
  public String getName() { return "file"; } public String getOriginalFilename() { return originalFilename; }
  public String getContentType() { return "application/octet-stream"; }
  public boolean isEmpty() { return getSize()==0; }
  public long getSize() { try { return Files.size(path); } catch(IOException e) { throw new UncheckedIOException(e); } }
  public byte[] getBytes() { throw new UnsupportedOperationException("Use streaming access for archives"); }
  public InputStream getInputStream() throws IOException { if(locked==null) return Files.newInputStream(path);
   locked.position(0);
   // Windows enforces the exclusive lock across file handles. Read through its owner.
   return new FilterInputStream(java.nio.channels.Channels.newInputStream(locked)) {
    @Override public void close() { /* process() owns the channel and lock. */ }
   }; }
  public void transferTo(File destination) throws IOException { Files.copy(path,destination.toPath()); }
 }
 private static ResponseStatusException bad(String message) { return new ResponseStatusException(HttpStatus.BAD_REQUEST,message); }
 private static ResponseStatusException conflict(String message) { return new ResponseStatusException(HttpStatus.CONFLICT,message); }
}

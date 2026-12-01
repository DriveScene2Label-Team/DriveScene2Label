package com.example.demo.nuscenes.client;

import com.example.demo.nuscenes.storage.UploadArchiveStore;
import java.io.*;
import java.net.*;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.nio.file.*;
import java.time.Duration;
import java.util.Set;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;
import tools.jackson.databind.ObjectMapper;

/** Internal worker protocol. The upload UUID survives retries and is never chosen by the archive. */
@Component
public class CameraIngestClient {
 private final URI base;
 private final String token;
 private final Duration connectTimeout,readTimeout,jobTimeout,pollInterval;
 private final ObjectMapper json;
 private final HttpClient uploader;

 public CameraIngestClient(ObjectMapper json,@Value("${camera-ingest.url:}") String url,
   @Value("${camera-ingest.token:}") String token,@Value("${camera-ingest.connect-timeout:5s}") Duration connectTimeout,
   @Value("${camera-ingest.read-timeout:120s}") Duration readTimeout,@Value("${camera-ingest.job-timeout:2h}") Duration jobTimeout,
   @Value("${camera-ingest.poll-interval:2s}") Duration pollInterval) {
  this.json=json;this.token=token;this.connectTimeout=connectTimeout;this.readTimeout=readTimeout;
  this.jobTimeout=jobTimeout;this.pollInterval=pollInterval;
  base=url.isBlank()?null:URI.create(url.endsWith("/")?url:url+"/");
  if(base!=null && (base.getHost()==null || !Set.of("http","https").contains(base.getScheme()) || base.getUserInfo()!=null
    || base.getQuery()!=null || base.getFragment()!=null || token.isBlank())) throw new IllegalArgumentException("Configure camera-ingest.url and camera-ingest.token together");
  for(var timeout:new Duration[]{connectTimeout,readTimeout,jobTimeout,pollInterval})
   if(timeout.isNegative() || timeout.toMillis()<1)throw new IllegalArgumentException("Camera ingest timeouts must be positive");
  uploader=HttpClient.newBuilder().connectTimeout(connectTimeout).version(HttpClient.Version.HTTP_1_1)
   .followRedirects(HttpClient.Redirect.NEVER).build();
 }
 public void convert(UUID id,Path archive,Path destination) {
  if(base==null)throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"카메라 변환 워커가 설정되지 않았습니다.");
  long deadline=System.nanoTime()+jobTimeout.toNanos();
  URI job=base.resolve("jobs/"+id);
  try {
   var request=HttpRequest.newBuilder(job).timeout(Duration.ofMillis(remaining(deadline)))
    .header("Authorization","Bearer "+token).header("Content-Type","application/octet-stream")
    .PUT(HttpRequest.BodyPublishers.ofFile(archive)).build();
   var accepted=uploader.send(request,HttpResponse.BodyHandlers.ofInputStream());
   try(var body=accepted.body()) { requireSuccess(accepted.statusCode()); }
   while(!completed(job,deadline))Thread.sleep(Math.min(pollInterval.toMillis(),remaining(deadline)));
   download(URI.create(job+"/archive"),destination,deadline);
  } catch(InterruptedException error) {
   Thread.currentThread().interrupt();
   throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"카메라 변환 대기가 중단되었습니다.",error);
  } catch(SocketTimeoutException|HttpTimeoutException error) {
   throw new ResponseStatusException(HttpStatus.GATEWAY_TIMEOUT,"카메라 변환 워커 응답 시간이 초과되었습니다.",error);
  } catch(IOException|tools.jackson.core.JacksonException error) {
   throw new ResponseStatusException(HttpStatus.BAD_GATEWAY,"카메라 변환 워커와 통신하지 못했습니다.",error);
  }
 }
 private boolean completed(URI job,long deadline) throws IOException {
  var status=connection(job,deadline);
  try {
   requireSuccess(status.getResponseCode());
   try(var body=status.getInputStream()) {
    byte[] bytes=body.readNBytes(16385);
    if(bytes.length>16384)throw invalid();
    var value=json.readTree(bytes);
    if(value==null || !value.isObject())throw invalid();
    return switch(value.path("state").asText()) {
     case "completed" -> true;
     case "queued","running" -> false;
     case "failed" -> {
      String reason=value.path("error").asText("변환 실패");
      throw new ResponseStatusException(HttpStatus.UNPROCESSABLE_ENTITY,"카메라 변환 실패: "+reason.substring(0,Math.min(reason.length(),400)));
     }
     default -> throw invalid();
    };
   }
  } finally { status.disconnect(); }
 }
 private void download(URI uri,Path destination,long deadline) throws IOException {
  var download=connection(uri,deadline);
  try {
   requireSuccess(download.getResponseCode());
   long size=download.getContentLengthLong();
   if(size>UploadArchiveStore.MAX_ARCHIVE_BYTES)throw oversized();
   try(var body=download.getInputStream();var output=Files.newOutputStream(destination,StandardOpenOption.CREATE_NEW)) {
    byte[] buffer=new byte[65536];long copied=0;int count;
    while((count=body.read(buffer))!=-1) {
     remaining(deadline);copied+=count;
     if(copied>UploadArchiveStore.MAX_ARCHIVE_BYTES)throw oversized();
     output.write(buffer,0,count);
    }
    if(copied==0 || (size>=0 && size!=copied))throw invalid();
   }
  } finally { download.disconnect(); }
 }
 private HttpURLConnection connection(URI url,long deadline) throws IOException {
  long left=remaining(deadline);
  var connection=(HttpURLConnection)url.toURL().openConnection();
  connection.setInstanceFollowRedirects(false);
  connection.setConnectTimeout((int)Math.min(Integer.MAX_VALUE,Math.min(left,connectTimeout.toMillis())));
  connection.setReadTimeout((int)Math.min(Integer.MAX_VALUE,Math.min(left,readTimeout.toMillis())));
  connection.setRequestProperty("Authorization","Bearer "+token);
  return connection;
 }
 private static long remaining(long deadline) throws SocketTimeoutException {
  long left=(deadline-System.nanoTime())/1_000_000;
  if(left<=0)throw new SocketTimeoutException("Camera ingest deadline exceeded");
  return left;
 }
 private static void requireSuccess(int code) {
  if(code==422)throw new ResponseStatusException(HttpStatus.UNPROCESSABLE_ENTITY,"워커가 카메라 입력을 읽지 못했습니다. rig.json과 이미지 채널·시각을 확인해 주세요.");
  if(code==413)throw oversized();
  if(code==409)throw new ResponseStatusException(HttpStatus.CONFLICT,"다른 ZIP이 이미 이 카메라 변환 작업 ID를 사용 중입니다.");
  if(code<200 || code>=300)throw new ResponseStatusException(HttpStatus.BAD_GATEWAY,"카메라 변환 워커 응답 오류 (HTTP "+code+")");
 }
 private static ResponseStatusException invalid() { return new ResponseStatusException(HttpStatus.BAD_GATEWAY,"카메라 변환 워커의 응답 형식이 올바르지 않습니다."); }
 private static ResponseStatusException oversized() { return new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE,"변환된 ZIP이 5 GB를 초과합니다."); }
}

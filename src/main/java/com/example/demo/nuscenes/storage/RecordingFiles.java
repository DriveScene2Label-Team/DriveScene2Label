package com.example.demo.nuscenes.storage;

import com.example.demo.nuscenes.client.RecordingClient;
import com.example.demo.nuscenes.dto.RecordingDtos.AiRequest;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class RecordingFiles {
 private final DatasetFiles files;
 private final RecordingClient ai;
 private final UploadArchiveStore archives;
 private final boolean remote;
 public RecordingFiles(@Value("${recording.root}") String root, @Value("${recording.remote-storage:false}") boolean remote,
                       RecordingClient ai, UploadArchiveStore archives) throws IOException {
  files=new DatasetFiles(root); this.remote=remote; this.ai=ai; this.archives=archives;
  if(remote) {
   if(!archives.enabled()) throw new IllegalArgumentException("Cloud recordings require the upload bucket");
   Files.createDirectories(files.root());
  }
 }
 public Path root() { return files.root(); }
 public boolean remote() { return remote; }
 public Path resolve(String path) throws IOException {
  if(path==null || path.contains("..") || path.contains("\\") || path.contains(":")) throw new IOException("Invalid recording path");
  return files.resolve(path);
 }
 private Path cachePath(String path) throws IOException {
  if(path==null || !path.matches("[1-9][0-9]*-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/scene-[0-9]{4}\\.rrd"))
   throw new IOException("Invalid recording path");
  Path target=root().toRealPath().resolve(path);
  Files.createDirectories(target.getParent());
  if(!target.getParent().toRealPath().equals(target.getParent()) || Files.isSymbolicLink(target)) throw new IOException("Invalid recording cache");
  return target;
 }
 public Path read(String path, long bytes, String checksum) throws IOException {
  if(!remote) return resolve(path);
  Path target=cachePath(path);
  if(Files.isRegularFile(target)) return resolve(path);
  return stage(path,bytes,checksum,null);
 }
 public Path exported(AiRequest request,String path,long bytes,String checksum) throws IOException {
  if(!remote) return resolve(path);
  String expected=request.recordingId()+"-"+request.executionToken()+"/"+request.sceneName()+".rrd";
  if(!expected.equals(path)) throw new IOException("Unexpected recording execution path");
  return stage(path,bytes,checksum,request);
 }
 private Path stage(String path,long bytes,String checksum,AiRequest request) throws IOException {
  Path target=cachePath(path), temp=Files.createTempFile(target.getParent(),".recording-",".part");
  try {
   if(request==null) archives.fetchRecording(path,temp,bytes);
   else ai.download(request,temp,bytes);
   if(Files.size(temp)!=bytes || !checksum.equals(sha256(temp))) throw new IOException("Recording checksum or length mismatch");
   if(request!=null) archives.putRecording(path,temp);
   Files.move(temp,target,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
   return resolve(path);
  } finally { Files.deleteIfExists(temp); }
 }
 public void purge(String path) throws IOException {
  if(!remote) return;
  archives.removeRecording(path);
  Files.deleteIfExists(cachePath(path));
 }
 public static String sha256(Path file) throws IOException {
  try(var input=Files.newInputStream(file)) {
   var digest=MessageDigest.getInstance("SHA-256"); byte[] buf=new byte[65536];
   for(int n;(n=input.read(buf))!=-1;) digest.update(buf,0,n);
   return HexFormat.of().formatHex(digest.digest());
  } catch(NoSuchAlgorithmException e) { throw new IllegalStateException(e); }
 }
}

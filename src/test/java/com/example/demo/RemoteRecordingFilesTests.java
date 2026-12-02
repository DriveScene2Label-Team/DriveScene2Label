package com.example.demo;

import com.example.demo.nuscenes.client.RecordingClient;
import com.example.demo.nuscenes.dto.RecordingDtos.AiRequest;
import com.example.demo.nuscenes.storage.RecordingFiles;
import com.example.demo.nuscenes.storage.UploadArchiveStore;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

class RemoteRecordingFilesTests {
 @Test void verifiesExportAndRestoresAnEmptyReplicaCache(@TempDir Path root) throws Exception {
  var ai=mock(RecordingClient.class);
  var archives=mock(UploadArchiveStore.class);
  when(archives.enabled()).thenReturn(true);
  var files=new RecordingFiles(root.toString(),true,ai,archives);
  var request=new AiRequest(1,UUID.randomUUID(),"scene-0061","token",null,null,List.of(),null,null);
  var path="1-"+request.executionToken()+"/scene-0061.rrd";
  byte[] content={82,82,70,50};
  var digest=RecordingFiles.sha256(Files.write(root.resolve("source.rrd"),content));
  doAnswer(call->Files.write((Path)call.getArgument(1),content)).when(ai).download(eq(request),any(Path.class),eq(4L));
  assertThatThrownBy(()->files.exported(request,path,4,"0".repeat(64))).isInstanceOf(IOException.class);
  verify(archives,never()).putRecording(anyString(),any());
  var file=files.exported(request,path,4,digest);
  verify(archives).putRecording(eq(path),any(Path.class));
  assertThat(Files.readAllBytes(file)).containsExactly(content);
  Files.delete(file);
  doAnswer(call->Files.write((Path)call.getArgument(1),content)).when(archives).fetchRecording(eq(path),any(Path.class),eq(4L));
  assertThat(Files.readAllBytes(files.read(path,4,digest))).containsExactly(content);
 }
}

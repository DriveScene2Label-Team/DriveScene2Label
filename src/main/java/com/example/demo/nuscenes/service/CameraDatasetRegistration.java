package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.importer.NuscenesImporter;
import com.example.demo.nuscenes.repository.AutoLabelRepository;
import com.example.demo.nuscenes.storage.DatasetFiles;
import java.io.IOException;
import java.nio.file.Files;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import tools.jackson.databind.ObjectMapper;

@Service
public class CameraDatasetRegistration {
 private final NuscenesImporter importer;
 private final AutoLabelRepository scenes;
 private final AutoLabelService labels;
 private final ObjectMapper json;
 public CameraDatasetRegistration(NuscenesImporter importer,AutoLabelRepository scenes,AutoLabelService labels,ObjectMapper json) {
  this.importer=importer;this.scenes=scenes;this.labels=labels;this.json=json;
 }
 @Transactional(rollbackFor=Exception.class)
 public NuscenesImporter.ImportResult register(DatasetFiles files,String key,String version,String inputKind) throws IOException {
  var manifest=files.root().resolve("ingest.json");
  if(!Files.isRegularFile(manifest) || Files.size(manifest)>1024*1024)throw invalidManifest();
  try {
   var value=json.readTree(Files.readAllBytes(files.resolve("ingest.json")));
   if(value==null || !inputKind.equals(value.path("input_kind").asText()))throw invalidManifest();
  } catch(tools.jackson.core.JacksonException error) { throw invalidManifest(); }
  var imported=importer.importUploaded(files,key,version);
  var targets=scenes.datasetScenes(imported.datasetId());
  if(targets.isEmpty())throw new ResponseStatusException(HttpStatus.BAD_GATEWAY,"변환 ZIP에 라벨링할 장면이 없습니다.");
  for(var target:targets)labels.enqueueImportedCamera(target);
  return imported;
 }
 private static ResponseStatusException invalidManifest() {
  return new ResponseStatusException(HttpStatus.BAD_GATEWAY,"변환 ZIP에 입력 센서와 일치하는 ingest.json이 없습니다.");
 }
}

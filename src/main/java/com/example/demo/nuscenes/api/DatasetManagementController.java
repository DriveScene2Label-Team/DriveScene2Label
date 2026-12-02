package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.service.DatasetDeletion;
import com.example.demo.nuscenes.service.UploadUsage;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api")
public class DatasetManagementController {
 private final UploadUsage accounts;
 private final DatasetDeletion deletion;
 public DatasetManagementController(UploadUsage accounts,DatasetDeletion deletion) {
  this.accounts=accounts; this.deletion=deletion;
 }
 @GetMapping("/me/storage")
 public UploadUsage.Usage storage(HttpServletRequest request) { return accounts.usage(accounts.owner(request)); }
 @DeleteMapping("/datasets/{id}")
 @ResponseStatus(HttpStatus.NO_CONTENT)
 public void dataset(@PathVariable long id,HttpServletRequest request) { deletion.delete(id,null,accounts.owner(request)); }
 @DeleteMapping(value="/datasets/{id}",params="defer=true")
 @ResponseStatus(HttpStatus.ACCEPTED)
 public java.util.Map<String,String> requestRemoval(@PathVariable long id,HttpServletRequest request) {
  deletion.requestRemoval(id,accounts.owner(request));
  return java.util.Map.of("status","DELETING");
 }
 @DeleteMapping("/datasets/{id}/scenes/{scene}")
 @ResponseStatus(HttpStatus.NO_CONTENT)
 public void scene(@PathVariable long id,@PathVariable long scene,HttpServletRequest request) { deletion.delete(id,scene,accounts.owner(request)); }
}

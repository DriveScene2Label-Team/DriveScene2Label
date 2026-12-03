package com.example.demo.nuscenes.api;

import com.example.demo.nuscenes.service.CatalogFrameLabels;
import com.example.demo.nuscenes.service.UploadUsage;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/datasets/{dataset}/camera-frames")
public class CatalogFrameLabelController {
    private final CatalogFrameLabels labels;
    private final boolean enabled;
    private final UploadUsage accounts;
    public record PhotoSelection(@jakarta.validation.constraints.NotEmpty @jakarta.validation.constraints.Size(max=1000)
        java.util.List<@jakarta.validation.constraints.NotNull @jakarta.validation.constraints.Positive Long> frameIds) {}
    @PostMapping("/labels/batch") @ResponseStatus(HttpStatus.ACCEPTED)
    public java.util.List<CatalogFrameLabels.PhotoStatus> enqueuePhotos(@PathVariable long dataset,
            @jakarta.validation.Valid @RequestBody PhotoSelection selection,HttpServletRequest request) {
        if(!enabled) throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"라벨링 워커가 꺼져 있습니다.");
        return labels.enqueuePhotos(dataset,selection.frameIds(),accounts.owner(request));
    }
    @PostMapping("/labels/batch/status")
    public java.util.List<CatalogFrameLabels.PhotoStatus> photoStatus(@PathVariable long dataset,
            @jakarta.validation.Valid @RequestBody PhotoSelection selection,HttpServletRequest request) {
        return labels.photoStatus(dataset,selection.frameIds(),accounts.owner(request));
    }
    public CatalogFrameLabelController(CatalogFrameLabels labels, UploadUsage accounts, @Value("${auto-label.worker.enabled:true}") boolean enabled) {
        this.labels=labels;
        this.accounts=accounts;
        this.enabled=enabled;
    }
    @GetMapping("/{frame}/label") public CatalogFrameLabels.State state(@PathVariable long dataset, @PathVariable long frame,HttpServletRequest request) {
        return labels.state(dataset,frame,accounts.owner(request));
    }
    /** Saves pending label deletions/restorations of one frame (the original result stays untouched). */
    @PutMapping("/{frame}/label/review")
    public CatalogFrameLabels.SavedReview review(@PathVariable long dataset, @PathVariable long frame,
            @jakarta.validation.Valid @RequestBody CatalogFrameLabels.ReviewRequest body, HttpServletRequest request) {
        return labels.review(dataset,frame,accounts.owner(request),body);
    }
    /** Download of the stored result with the saved deletions applied. */
    @GetMapping("/{frame}/label/reviewed")
    public org.springframework.http.ResponseEntity<tools.jackson.databind.JsonNode> reviewed(@PathVariable long dataset,
            @PathVariable long frame, HttpServletRequest request) {
        var body = labels.reviewed(dataset,frame,accounts.owner(request));
        return org.springframework.http.ResponseEntity.ok()
            .header(org.springframework.http.HttpHeaders.CONTENT_DISPOSITION,
                "attachment; filename=\"frame-"+frame+"-reviewed-v"+body.path("review").path("version").asInt()+".json\"")
            .body(body);
    }
    @PostMapping("/{frame}/label") @ResponseStatus(HttpStatus.ACCEPTED)
    public CatalogFrameLabels.State enqueue(@PathVariable long dataset, @PathVariable long frame,HttpServletRequest request) {
        if(!enabled) throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"라벨링 워커가 꺼져 있습니다.");
        return labels.enqueue(dataset,frame,accounts.owner(request));
    }
    @GetMapping("/scenes/{scene}/label")
    public CatalogFrameLabels.SceneState sceneState(@PathVariable long dataset,@PathVariable long scene,HttpServletRequest request) {
        return labels.sceneState(dataset,scene,accounts.owner(request));
    }
    @PostMapping("/scenes/{scene}/label") @ResponseStatus(HttpStatus.ACCEPTED)
    public CatalogFrameLabels.SceneState enqueueScene(@PathVariable long dataset,@PathVariable long scene,HttpServletRequest request) {
        if (!enabled) throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"라벨링 워커가 꺼져 있습니다.");
        return labels.enqueueScene(dataset,scene,accounts.owner(request));
    }
}

package com.example.demo.nuscenes.service;

import com.example.demo.nuscenes.client.AiErrors;
import com.example.demo.nuscenes.client.AutoLabelClient;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClientException;

@Component
@ConditionalOnProperty(name="auto-label.worker.enabled",havingValue="true",matchIfMissing=true)
public class CatalogFrameLabelWorker {
    private static final Logger log = LoggerFactory.getLogger(CatalogFrameLabelWorker.class);
    private final CatalogFrameLabels jobs;
    private final AutoLabelClient ai;
    public CatalogFrameLabelWorker(CatalogFrameLabels jobs, AutoLabelClient ai) { this.jobs=jobs; this.ai=ai; }

    @Scheduled(fixedDelayString="${auto-label.poll-delay-ms:5000}",scheduler="autoLabelScheduler")
    public boolean tick() {
        var next=jobs.claim();
        if(next.isEmpty()) return false;
        var work=next.get();
        long started = System.nanoTime();
        log.info("[VESPA_FRAME] frame={} attempt={} event=started lidar={}",work.frameId(),work.token(),work.lidarPath()!=null);
        try {
            var result=ai.runFrame(work);
            if (result==null || result.path("frameId").asLong(-1)!=work.frameId()
                    || result.path("width").asInt(-1)!=work.width() || result.path("height").asInt(-1)!=work.height()
                    || !result.path("useLidar").isBoolean() || result.path("useLidar").asBoolean()!=(work.lidarPath()!=null)
                    || result.path("geometryVersion").asInt(-1)!=2 || !result.path("boxes3d").isArray()
                    || !result.path("labels").isArray()) throw new IllegalArgumentException("Unexpected frame result");
            if (jobs.finish(work,"COMPLETED",result,null)) {
                log.info("[VESPA_FRAME] frame={} attempt={} event=completed labels={} worker_ms={} model_seconds={} scene={} gt_metrics={}",
                        work.frameId(),work.token(),result.path("labels").size(),(System.nanoTime()-started)/1_000_000,
                        result.path("elapsedSeconds"),result.get("scene3d"),result.get("evaluation"));
            } else {
                log.info("[VESPA_FRAME] frame={} attempt={} event=claim_expired",work.frameId(),work.token());
            }
        } catch (RestClientException | IllegalArgumentException e) {
            String code=e instanceof RestClientException ? AiErrors.code(e) : "RESULT_VALIDATION_FAILED";
            boolean retry = "GPU_BUSY".equals(code) || "VESPA_BUSY".equals(code);
            jobs.finish(work,retry ? "PENDING" : "FAILED",null,code);
            log.warn("[VESPA_FRAME] frame={} event={} code={}",work.frameId(),retry?"deferred":"failed",code);
        }
        return true;
    }
}

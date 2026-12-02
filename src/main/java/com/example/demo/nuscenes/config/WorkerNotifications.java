package com.example.demo.nuscenes.config;

import com.example.demo.nuscenes.service.*;
import jakarta.annotation.PreDestroy;
import java.sql.SQLException;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.sql.DataSource;
import org.postgresql.PGConnection;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.core.task.TaskExecutor;
import org.springframework.stereotype.Component;

/** Commit-time hints for idle workers. Periodic claims recover missed hints after downtime. */
@Component
public class WorkerNotifications {
    private static final Logger log = LoggerFactory.getLogger(WorkerNotifications.class);
    private final DataSource db;
    private final Map<String, Runnable> groups = new HashMap<>();
    private volatile boolean stopping;
    private Thread listener;

    public WorkerNotifications(DataSource db, AutoLabelScheduling schedulers,
            ObjectProvider<ChunkedDatasetUploadWorker> uploads, ObjectProvider<UploadCleanupWorker> cleanup,
            ObjectProvider<AutoLabelWorker> labels, ObjectProvider<DatasetSearchIndexWorker> indexes,
            ObjectProvider<RecordingWorker> recordings, ObjectProvider<CatalogFrameLabelWorker> frameLabels) {
        this.db = db;
        uploads.ifAvailable(w -> register("upload", schedulers.uploadScheduler(), w::tick));
        cleanup.ifAvailable(w -> {
            register("dataset_removal", schedulers.cleanupScheduler(), w::purgeDataset);
            register("upload_cleanup", schedulers.cleanupScheduler(), w::purge);
            register("recording_cleanup", schedulers.cleanupScheduler(), w::purgeRecording);
        });
        labels.ifAvailable(w -> register("label", schedulers.autoLabelScheduler(), w::runNextJob));
        frameLabels.ifAvailable(w -> register("frame_label", schedulers.autoLabelScheduler(), w::tick));
        indexes.ifAvailable(w -> register("index", schedulers.indexScheduler(), w::tick));
        recordings.ifAvailable(w -> register("recording", schedulers.recordingScheduler(), w::runNextRecording));
    }

    @FunctionalInterface
    private interface Work { boolean run() throws Exception; }

    private void register(String name, TaskExecutor executor, Work work) {
        var queued = new AtomicBoolean();
        groups.put(name, () -> {
            if (!queued.compareAndSet(false, true)) return;
            try {
                executor.execute(() -> {
                    queued.set(false); // Keep one follow-up wake while a long job is running.
                    // Notifications can be folded on commit. Yield the executor between claims.
                    try { if (work.run() && !stopping) groups.get(name).run(); }
                    catch (Exception e) { log.error("Worker wake failed for {}", name, e); }
                });
            } catch (RuntimeException e) {
                queued.set(false);
                throw e;
            }
        });
    }

    @EventListener(ApplicationReadyEvent.class)
    public void start() {
        if (groups.isEmpty()) return;
        if (db instanceof com.zaxxer.hikari.HikariDataSource pool && pool.getMaximumPoolSize() == 1) {
            log.info("Single-connection pool uses scheduled worker claims");
            return;
        }
        listener = Thread.ofVirtual().name("worker-notifications").start(this::listen);
    }

    private void listen() {
        while (!stopping) {
            try (var connection = db.getConnection(); var sql = connection.createStatement()) {
                connection.setAutoCommit(true);
                sql.execute("LISTEN ds2l_work");
                try {
                    var pg = connection.unwrap(PGConnection.class);
                    groups.values().forEach(Runnable::run);
                    while (!stopping) {
                        for (var event : pg.getNotifications(1000)) {
                            Runnable wake = groups.get(event.getParameter());
                            if (wake != null && !stopping) wake.run();
                        }
                    }
                } finally {
                    sql.execute("UNLISTEN ds2l_work");
                }
            } catch (SQLException | RuntimeException e) {
                if (stopping) return;
                log.warn("Worker notification connection interrupted; polling continues", e);
                try { Thread.sleep(3000); }
                catch (InterruptedException interrupted) { return; }
            }
        }
    }

    @PreDestroy
    public void stop() {
        stopping = true;
        if (listener != null) listener.interrupt();
    }
}

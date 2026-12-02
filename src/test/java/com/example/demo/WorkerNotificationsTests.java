package com.example.demo;

import com.example.demo.nuscenes.storage.DatasetStorage;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.transaction.support.TransactionTemplate;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;

@SpringBootTest(properties={
    "auto-label.worker.enabled=false","recording.worker.enabled=false","uploads.worker.enabled=true",
    "uploads.cleanup-interval-ms=3600000","nuscenes.import.enabled=false",
    "spring.datasource.url=${TEST_DB_URL:jdbc:postgresql://localhost:55432/drivescene_test}",
    "spring.datasource.username=${TEST_DB_USERNAME:drivescene}","spring.datasource.password=${TEST_DB_PASSWORD:}"})
@DirtiesContext
class WorkerNotificationsTests {
    @Autowired JdbcClient jdbc;
    @Autowired TransactionTemplate tx;
    @MockitoSpyBean DatasetStorage storage;

    @Test void committedCleanupBatchDrainsWhileRolledBackEntryIsNeverProcessed() throws Exception {
        var rolledBack = UUID.randomUUID();
        tx.executeWithoutResult(status -> {
            enqueue(rolledBack);
            status.setRollbackOnly();
        });
        var first = UUID.randomUUID();
        var second = UUID.randomUUID();
        var completed = new CountDownLatch(2);
        doAnswer(call -> { completed.countDown(); return null; }).when(storage).purgeUpload(first);
        doAnswer(call -> { completed.countDown(); return null; }).when(storage).purgeUpload(second);
        tx.executeWithoutResult(status -> {
            enqueue(first);
            enqueue(second);
            enqueue(first);
            assertThat(completed.getCount()).isEqualTo(2);
        });
        assertThat(completed.await(8, TimeUnit.SECONDS)).isTrue();
        verify(storage).purgeUpload(first);
        verify(storage).purgeUpload(second);
        verify(storage, never()).purgeUpload(rolledBack);
    }

    private void enqueue(UUID id) {
        jdbc.sql("INSERT INTO upload_archive_cleanup VALUES (:id) ON CONFLICT DO NOTHING")
            .param("id", id).update();
    }
}

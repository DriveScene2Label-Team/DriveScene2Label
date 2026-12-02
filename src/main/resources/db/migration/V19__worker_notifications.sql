-- NOTIFY is delivered on commit; the queue tables remain the source of truth.
CREATE FUNCTION notify_worker_group() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('ds2l_work', TG_ARGV[0]);
    RETURN NULL;
END $$;

CREATE TRIGGER wake_upload AFTER UPDATE OF status ON dataset_upload_session
    FOR EACH ROW WHEN (NEW.status = 'QUEUED' AND OLD.status <> NEW.status)
    EXECUTE FUNCTION notify_worker_group('upload');
CREATE TRIGGER wake_label AFTER INSERT ON auto_label_job
    FOR EACH ROW WHEN (NEW.status = 'PENDING') EXECUTE FUNCTION notify_worker_group('label');
CREATE TRIGGER wake_recording AFTER INSERT ON scene_recording
    FOR EACH ROW WHEN (NEW.status = 'PENDING') EXECUTE FUNCTION notify_worker_group('recording');
CREATE TRIGGER wake_upload_cleanup AFTER INSERT ON upload_archive_cleanup
    FOR EACH ROW EXECUTE FUNCTION notify_worker_group('upload_cleanup');
CREATE TRIGGER wake_recording_cleanup AFTER INSERT ON recording_archive_cleanup
    FOR EACH ROW EXECUTE FUNCTION notify_worker_group('recording_cleanup');
CREATE TRIGGER wake_index AFTER INSERT ON dataset_search_index
    FOR EACH ROW WHEN (NEW.status = 'PENDING') EXECUTE FUNCTION notify_worker_group('index');
CREATE TRIGGER wake_index_retry AFTER UPDATE OF status ON dataset_search_index
    FOR EACH ROW WHEN (NEW.status = 'PENDING' AND OLD.status IN ('FAILED', 'COMPLETED'))
    EXECUTE FUNCTION notify_worker_group('index');

-- Previously every idle claim scanned the upload catalog to discover missing indexes.
CREATE FUNCTION queue_uploaded_dataset_index() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO dataset_search_index(dataset_id,status) VALUES (NEW.id,'PENDING')
    ON CONFLICT (dataset_id) DO NOTHING;
    RETURN NULL;
END $$;
CREATE TRIGGER queue_uploaded_dataset_index AFTER INSERT OR UPDATE OF storage_key ON dataset
    FOR EACH ROW WHEN (NEW.storage_key = 'uploads') EXECUTE FUNCTION queue_uploaded_dataset_index();
INSERT INTO dataset_search_index(dataset_id,status)
    SELECT id,'PENDING' FROM dataset WHERE storage_key='uploads' ON CONFLICT DO NOTHING;

CREATE TABLE catalog_frame_label (
    frame_id bigint PRIMARY KEY REFERENCES camera_catalog_frame(id) ON DELETE CASCADE,
    status text NOT NULL CHECK (status IN ('PENDING','RUNNING','COMPLETED','FAILED')),
    ready_at timestamptz NOT NULL DEFAULT now(),
    claimed_at timestamptz,
    execution_token uuid,
    result jsonb,
    error_code text
);
CREATE INDEX catalog_frame_label_queue ON catalog_frame_label(ready_at, frame_id)
    WHERE status IN ('PENDING','RUNNING');
CREATE TRIGGER wake_catalog_frame_label AFTER INSERT OR UPDATE OF status ON catalog_frame_label
    FOR EACH ROW WHEN (NEW.status='PENDING') EXECUTE FUNCTION notify_worker_group('frame_label');

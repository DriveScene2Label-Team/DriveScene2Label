CREATE TABLE recording_archive_cleanup (relative_path text PRIMARY KEY);

CREATE FUNCTION enqueue_recording_archive_cleanup() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO recording_archive_cleanup(relative_path) VALUES (OLD.relative_path)
        ON CONFLICT DO NOTHING;
    RETURN OLD;
END;
$$;

CREATE TRIGGER recording_archive_after_delete AFTER DELETE ON scene_recording FOR EACH ROW
WHEN (OLD.relative_path IS NOT NULL)
EXECUTE FUNCTION enqueue_recording_archive_cleanup();

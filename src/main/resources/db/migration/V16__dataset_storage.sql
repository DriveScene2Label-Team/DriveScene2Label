ALTER TABLE dataset_upload_session ADD COLUMN owner_id text;
ALTER TABLE dataset_upload_session ADD COLUMN direct_upload boolean NOT NULL DEFAULT false;
CREATE INDEX idx_upload_owner ON dataset_upload_session(owner_id, status);
CREATE TABLE upload_archive_cleanup (upload_id uuid PRIMARY KEY);

-- Dataset rows own their catalog. The composite keys below also scope cascades
-- to one dataset when different imports reuse the same nuScenes tokens.
DO $$
DECLARE fk record;
BEGIN
 FOR fk IN SELECT conrelid::regclass AS child, conname, pg_get_constraintdef(oid) AS definition
   FROM pg_constraint WHERE contype='f' AND confdeltype='a' AND (
     confrelid='dataset'::regclass OR
     (confrelid='scene'::regclass AND conrelid IN ('sample'::regclass,'scene_recording'::regclass)) OR
     (confrelid='sample'::regclass AND conrelid IN ('sample_data'::regclass,'gt_annotation'::regclass)) OR
     (confrelid='sample_data'::regclass AND conrelid='image_embedding'::regclass) OR
     (confrelid='gt_annotation'::regclass AND conrelid='annotation_attribute'::regclass) OR
     (confrelid='auto_label_job'::regclass AND conrelid='label_document'::regclass) OR
     (confrelid='map_asset'::regclass AND conrelid='map_log'::regclass))
 LOOP
   EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I, ADD CONSTRAINT %I %s ON DELETE CASCADE',
                  fk.child, fk.conname, fk.conname, fk.definition);
 END LOOP;
END $$;

-- Camera catalog in the existing public schema. No database CREATE privilege needed.
-- Existing nuScenes/Flyway tables are unchanged.

CREATE TABLE public.camera_schema_migration (
    version INTEGER PRIMARY KEY,
    checksum CHAR(64) NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE public.camera_dataset (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_key TEXT NOT NULL UNIQUE,
    dataset_type TEXT NOT NULL CHECK (dataset_type = 'KITTI_OBJECT'),
    source_split TEXT NOT NULL,
    selection_description TEXT NOT NULL,
    source_url TEXT NOT NULL,
    s3_bucket TEXT NOT NULL,
    s3_key TEXT NOT NULL,
    archive_sha256 CHAR(64) NOT NULL,
    archive_bytes BIGINT NOT NULL CHECK (archive_bytes > 0),
    manifest JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE public.camera_frame (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id BIGINT NOT NULL REFERENCES public.camera_dataset(id),
    source_frame_id VARCHAR(6) NOT NULL CHECK (source_frame_id ~ '^[0-9]{6}$'),
    image_width INTEGER NOT NULL CHECK (image_width > 0),
    image_height INTEGER NOT NULL CHECK (image_height > 0),
    coordinate_frame TEXT NOT NULL DEFAULT 'KITTI_RECTIFIED_CAMERA'
        CHECK (coordinate_frame = 'KITTI_RECTIFIED_CAMERA'),
    calibration JSONB NOT NULL,
    UNIQUE(dataset_id, source_frame_id)
);

CREATE TABLE public.camera_asset (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    frame_id BIGINT NOT NULL REFERENCES public.camera_frame(id),
    kind TEXT NOT NULL CHECK (kind IN ('image_2', 'calib', 'label_2')),
    archive_member TEXT NOT NULL,
    sha256 CHAR(64) NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    UNIQUE(frame_id, kind)
);

CREATE TABLE public.camera_annotation_gt (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    frame_id BIGINT NOT NULL REFERENCES public.camera_frame(id),
    source_line INTEGER NOT NULL CHECK (source_line > 0),
    annotation_kind TEXT NOT NULL CHECK (annotation_kind IN ('BOX_3D', 'IGNORE_2D')),
    category TEXT NOT NULL,
    truncated DOUBLE PRECISION NOT NULL,
    occluded INTEGER NOT NULL,
    alpha DOUBLE PRECISION NOT NULL,
    bbox_xyxy DOUBLE PRECISION[] NOT NULL CHECK (array_length(bbox_xyxy, 1) = 4),
    dimensions_hwl DOUBLE PRECISION[],
    bottom_center_xyz DOUBLE PRECISION[],
    geometric_center_xyz DOUBLE PRECISION[],
    rotation_y DOUBLE PRECISION,
    raw_line TEXT NOT NULL,
    UNIQUE(frame_id, source_line),
    CHECK (
        (annotation_kind = 'IGNORE_2D' AND category = 'DontCare'
         AND dimensions_hwl IS NULL AND bottom_center_xyz IS NULL
         AND geometric_center_xyz IS NULL AND rotation_y IS NULL)
        OR
        (annotation_kind = 'BOX_3D' AND category <> 'DontCare'
         AND dimensions_hwl IS NOT NULL AND bottom_center_xyz IS NOT NULL
         AND geometric_center_xyz IS NOT NULL
         AND array_length(dimensions_hwl, 1) = 3
         AND dimensions_hwl[1] > 0 AND dimensions_hwl[2] > 0 AND dimensions_hwl[3] > 0
         AND array_length(bottom_center_xyz, 1) = 3
         AND array_length(geometric_center_xyz, 1) = 3 AND rotation_y IS NOT NULL)
    )
);

CREATE INDEX annotation_gt_frame_category ON public.camera_annotation_gt(frame_id, category);

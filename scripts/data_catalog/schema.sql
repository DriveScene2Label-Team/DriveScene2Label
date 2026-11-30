-- Additive multi-dataset registry. Existing nuScenes and KITTI tables remain authoritative.
CREATE TABLE public.data_catalog_migration (
 version INTEGER PRIMARY KEY, checksum CHAR(64) NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE public.data_catalog_dataset (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_key TEXT NOT NULL UNIQUE, family TEXT NOT NULL, name TEXT NOT NULL,
 source_version TEXT NOT NULL, source_split TEXT NOT NULL, description TEXT NOT NULL,
 source_url TEXT NOT NULL, license TEXT NOT NULL, license_url TEXT NOT NULL,
 modalities TEXT[] NOT NULL, label_types TEXT[] NOT NULL,
 manifest_sha256 CHAR(64) NOT NULL, manifest JSONB NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('READY','FAILED')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE public.data_catalog_archive (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_id BIGINT NOT NULL REFERENCES public.data_catalog_dataset(id),
 name TEXT NOT NULL, s3_bucket TEXT NOT NULL, s3_key TEXT NOT NULL,
 sha256 CHAR(64) NOT NULL, size_bytes BIGINT NOT NULL CHECK(size_bytes>0),
 UNIQUE(dataset_id,name), UNIQUE(id,dataset_id)
);
CREATE TABLE public.data_catalog_sequence (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_id BIGINT NOT NULL REFERENCES public.data_catalog_dataset(id),
 source_id TEXT NOT NULL, metadata JSONB NOT NULL DEFAULT '{}',
 UNIQUE(dataset_id,source_id), UNIQUE(id,dataset_id)
);
CREATE TABLE public.data_catalog_frame (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_id BIGINT NOT NULL REFERENCES public.data_catalog_dataset(id),
 source_id TEXT NOT NULL, sequence_id BIGINT, timestamp_us BIGINT,
 width INTEGER NOT NULL CHECK(width>0), height INTEGER NOT NULL CHECK(height>0),
 metadata JSONB NOT NULL DEFAULT '{}',
 UNIQUE(dataset_id,source_id), UNIQUE(id,dataset_id),
 FOREIGN KEY(sequence_id,dataset_id) REFERENCES public.data_catalog_sequence(id,dataset_id)
);
CREATE TABLE public.data_catalog_asset (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_id BIGINT NOT NULL REFERENCES public.data_catalog_dataset(id),
 frame_id BIGINT, archive_id BIGINT NOT NULL,
 path TEXT NOT NULL, kind TEXT NOT NULL, sensor TEXT, content_type TEXT NOT NULL,
 size_bytes BIGINT NOT NULL CHECK(size_bytes>0), sha256 CHAR(64) NOT NULL,
 metadata JSONB NOT NULL DEFAULT '{}',
 UNIQUE(dataset_id,path), UNIQUE(id,dataset_id),
 FOREIGN KEY(frame_id,dataset_id) REFERENCES public.data_catalog_frame(id,dataset_id),
 FOREIGN KEY(archive_id,dataset_id) REFERENCES public.data_catalog_archive(id,dataset_id)
);
CREATE INDEX data_catalog_asset_frame ON public.data_catalog_asset(frame_id,kind);
CREATE TABLE public.data_catalog_annotation (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_id BIGINT NOT NULL REFERENCES public.data_catalog_dataset(id),
 frame_id BIGINT NOT NULL, source_id TEXT NOT NULL, kind TEXT NOT NULL,
 category TEXT, coordinate_frame TEXT, origin TEXT NOT NULL CHECK(origin IN ('GROUND_TRUTH','PREDICTION','HUMAN')),
 payload JSONB NOT NULL,
 UNIQUE(frame_id,source_id),
 FOREIGN KEY(frame_id,dataset_id) REFERENCES public.data_catalog_frame(id,dataset_id)
);
CREATE INDEX data_catalog_annotation_dataset ON public.data_catalog_annotation(dataset_id,kind);
CREATE TABLE public.data_catalog_ingestion (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 dataset_id BIGINT NOT NULL REFERENCES public.data_catalog_dataset(id),
 manifest_sha256 CHAR(64) NOT NULL, metrics JSONB NOT NULL,
 completed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

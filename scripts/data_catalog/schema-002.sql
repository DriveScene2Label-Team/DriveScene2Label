-- Native KITTI labels may legitimately be empty (zero annotated objects).
ALTER TABLE public.data_catalog_asset DROP CONSTRAINT data_catalog_asset_size_bytes_check;
ALTER TABLE public.data_catalog_asset ADD CONSTRAINT data_catalog_asset_size_bytes_check CHECK(size_bytes >= 0);

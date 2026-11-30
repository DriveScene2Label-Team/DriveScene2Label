import { getJson } from '@/api/http';

export interface CatalogDataset {
  id: string; backend: 'catalog' | 'kitti' | 'nuscenes'; family: string; name: string;
  source_version: string; source_split: string; description: string;
  source_url: string; license: string; license_url: string; modalities: string[]; label_types: string[];
  status: string; created_at: string | null; frame_count: number; sequence_count: number | null;
  file_count: number; total_bytes: number | null; annotation_count: number;
  thumbnail_url: string | null; browse_url: string | null;
}
export interface CatalogFrame { id: number; source_id: string; width: number; height: number; sequence: string | null; image_url: string; annotation_count: number }
export interface CatalogFile { id: number; path: string; kind: string; sensor: string | null; size_bytes: number | null; sha256: string | null; archive: string | null }
export interface CatalogDetail {
  dataset: CatalogDataset; frames: CatalogFrame[]; frames_limit: number;
  archives: Array<{name: string; s3_bucket?: string; s3_key?: string; sha256?: string; size_bytes: number}>;
  metrics: Array<{method: string; rows: number; database_seconds_before_commit: number; transfer_workers: number}>;
}
export interface CatalogFrameDetail {
  id: number; source_id: string; width: number; height: number;
  assets: Array<{id: number; path: string; kind: string; size_bytes: number}>;
  annotations: Array<{source_id: string; kind: string; category: string | null; coordinate_frame: string | null; origin: string; payload: Record<string, unknown>}>;
  segmentation_preview?: CatalogSegmentationPreview | null;
}
export interface CatalogSegmentationPreview {
  asset_id: number; url: string;
  classes: Array<{id: number; name: string; source_name: string; color: string; transparent: boolean}>;
}
const base = '/api/data-catalog/datasets';
export const datasetCatalogQuery = () => ({queryKey: ['data-catalog'], queryFn: ({signal}: {signal: AbortSignal}) => getJson<{datasets: CatalogDataset[]}>(base, signal), staleTime: 30_000});
export const datasetDetailQuery = (id: string) => ({queryKey: ['data-catalog', id], queryFn: ({signal}: {signal: AbortSignal}) => getJson<CatalogDetail>(`${base}/${id}`, signal), staleTime: 30_000});
export const datasetFilesQuery = (id: string, offset: number) => ({queryKey: ['data-catalog', id, 'files', offset], queryFn: ({signal}: {signal: AbortSignal}) => getJson<{items: CatalogFile[]; next_offset: number | null; offset: number}>(`${base}/${id}/files?offset=${offset}`, signal), staleTime: 30_000});
export const datasetFrameQuery = (id: string, frame: number) => ({queryKey: ['data-catalog', id, 'frame', frame, 'gt-preview-v1'], queryFn: ({signal}: {signal: AbortSignal}) => getJson<CatalogFrameDetail>(`${base}/${id}/frames/${frame}`, signal), staleTime: Infinity});
export function formatBytes(bytes: number | null): string {
  if (bytes == null) return '용량 정보 없음';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}
export const labelName = (type: string) => ({BOX_3D: '3D 박스', IGNORE_2D: '제외 영역', SEMANTIC_MASK: '분할 마스크'}[type] ?? type);

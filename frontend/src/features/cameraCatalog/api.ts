import { getJson } from '@/api/http';

export type Vec3 = [number, number, number];
export interface CameraFrameRef {
  id: number;
  source_frame_id: string;
  image_width: number;
  image_height: number;
}
export interface CameraCatalog {
  dataset_key: string;
  frames: CameraFrameRef[];
  counts: { BOX_3D: number; IGNORE_2D: number };
  categories: Array<{ category: string; count: number }>;
  archive_bytes: number;
  annotation_origin: 'GROUND_TRUTH';
}
export interface CameraAnnotation {
  id: number;
  source_line: number;
  annotation_kind: 'BOX_3D' | 'IGNORE_2D';
  category: string;
  truncated: number;
  occluded: number;
  bbox_xyxy: [number, number, number, number];
  dimensions_hwl: Vec3 | null;
  bottom_center_xyz: Vec3 | null;
  geometric_center_xyz: Vec3 | null;
  rotation_y: number | null;
  corners?: Array<{ xyz: Vec3; uv: [number, number] | null }>;
}
export interface CameraFrame extends CameraFrameRef {
  image_url: string;
  annotations: CameraAnnotation[];
  edges: Array<[number, number]>;
}
export const cameraImageUrl = (id: string) => `/api/camera-catalog/images/${id}.png`;
export const cameraCatalogQuery = () => ({
  queryKey: ['camera-catalog', 'kitti'] as const,
  queryFn: ({ signal }: { signal: AbortSignal }) => getJson<CameraCatalog>('/api/camera-catalog/summary', signal),
  staleTime: 60_000,
});
export const cameraFrameQuery = (id: string) => ({
  queryKey: ['camera-catalog', 'kitti', 'frame', id] as const,
  queryFn: ({ signal }: { signal: AbortSignal }) => getJson<CameraFrame>(`/api/camera-catalog/frame/${id}`, signal),
  staleTime: Infinity,
});

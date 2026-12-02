import { getJson } from '@/api/http';

export type SensorKind = 'lidar' | 'camera' | 'unknown';
export interface RegisteredDataset {
  id: number;
  name: string;
  version: string;
  sensorKind: SensorKind;
  sceneCount: number;
  frameCount: number;
  fileCount: number;
  hasCamera: boolean;
  hasRadar: boolean;
  convertedInput: boolean;
  hasLabels: boolean;
  sizeBytes: number | null;
  canDelete: boolean;
  thumbnailUrl?: string | null;
}
export const registeredLibraryQuery = () => ({
  queryKey: ['datasets', 'library'] as const,
  queryFn: ({signal}: {signal: AbortSignal}) => getJson<RegisteredDataset[]>('/api/datasets/library', signal),
});
export const sensorLabel = {lidar: 'LiDAR 포함', camera: 'LiDAR 없음', unknown: '센서 미확인'};

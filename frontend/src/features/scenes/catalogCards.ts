import { searchUrl } from '@/app/urls';
import { labelName, type CatalogDataset } from '@/features/cameraCatalog/datasets';
import { sensorLabel, type RegisteredDataset, type SensorKind } from './registeredLibrary';

export interface CatalogCard {
  key: string;
  family: string;
  title: string;
  description: string;
  tags: string[];
  sensor: SensorKind;
  frames: number;
  files: number;
  bytes: number | null;
  source: string;
  href: string;
  thumbnail?: string | null;
  deletion?: { datasetId: number; name: string };
}

export function registeredCard(d: RegisteredDataset): CatalogCard {
  const family = ({'camvid-segnet':'CamVid','kitti-object-camera':'KITTI','a2d2-front':'A2D2','inferred-files':'자동 인식'} as Record<string,string>)[d.version];
  const title = d.name === d.version + '.tgz' || d.name === d.version + '.tar.gz' || d.name === d.version + '.zip'
    ? 'nuScenes · ' + d.version : d.name.replace(/\.(?:tar\.gz|zip|tgz)$/i, '');
  const tags = [];
  if (d.hasCamera) tags.push('카메라');
  if (d.sensorKind === 'lidar') tags.push('LiDAR');
  if (d.hasRadar) tags.push('레이더');
  if (d.hasLabels) tags.push(family === 'CamVid' ? '분할 마스크' : family === '자동 인식' ? '연결된 라벨' : '3D 박스');
  else if (d.frameCount > 0) tags.push('원본 라벨 없음');
  if (family === 'KITTI') tags.push('카메라 보정값');
  const sceneSummary = d.sceneCount ? '씬 ' + d.sceneCount.toLocaleString('ko-KR') + '개' : '등록된 씬 없음';
  return {
    key: String(d.id), family: family ?? (d.convertedInput ? '사용자 센서' : 'NUSCENES'),
    title, description: family ? d.name : d.name + ' · ' + sceneSummary, tags, sensor: d.sensorKind, frames: d.frameCount,
    files: d.fileCount, bytes: d.sizeBytes, source: d.version + ' · #' + d.id, href: d.version === 'inferred-files' ? '/datasets/'+d.id+'/schema' : searchUrl(d.id),
    thumbnail: d.thumbnailUrl,
    deletion: d.canDelete ? {datasetId: d.id, name: d.name + ' (#' + d.id + ')'} : undefined,
  };
}

export function localCard(d: CatalogDataset): CatalogCard {
  const modalityNames: Record<string, string> = {camera: '카메라', lidar: 'LiDAR', radar: '레이더'};
  return {
    key: d.id, family: d.family, title: d.name, description: d.description,
    tags: [...d.modalities.map(m => modalityNames[m] ?? m), ...d.label_types.filter(t => t !== 'IGNORE_2D').map(labelName)],
    sensor: d.modalities.includes('lidar') ? 'lidar' : d.modalities.includes('camera') ? 'camera' : 'unknown',
    frames: d.frame_count, files: d.file_count, bytes: d.total_bytes, source: d.source_split,
    href: '/datasets/' + d.id, thumbnail: d.thumbnail_url,
  };
}

export function matchesCard(card: CatalogCard, term: string) {
  return [card.title, card.family, card.description, card.source, sensorLabel[card.sensor], ...card.tags]
    .join(' ').toLocaleLowerCase('ko-KR').includes(term);
}

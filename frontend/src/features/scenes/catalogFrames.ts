import { getJson } from '@/api/http';

export interface CatalogFrame {
  id: number;
  imagePath: string;
  split: string;
  width: number;
  height: number;
  hasMask: boolean;
  hasBoxes: boolean;
}

export const PAGE_SIZE = 50;
export const frameName = (path: string) => path.split('/').pop() ?? path;

export interface NativeScene {id:number; name:string; frames:number; total:number}
export function catalogFramesQuery(id: string, offset: number, search: string, scene?: string|null) {
  const base = '/api/datasets/' + id + '/camera-frames';
  return {
    queryKey: ['camera-frames', id, offset, search, scene],
    queryFn: ({signal}: {signal: AbortSignal}) => getJson<CatalogFrame[]>(
      scene ? base+'/scenes/'+encodeURIComponent(scene)+'/frames?offset='+offset :
        search ? base + '/search?q=' + encodeURIComponent(search) : base + '?offset=' + offset, signal),
  };
}

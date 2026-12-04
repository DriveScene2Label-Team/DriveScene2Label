import { lazy, Suspense, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { toApiError } from '@/api/http';
import type { NativeBox } from '@/features/labeling/NativeGroundTruth';
import { predictionCorners, type Label3dSource } from './geometry';
import { readNpzPoints } from './npz';
import type { WorldBox } from './FrameWorld3D';

const FrameWorld3D = lazy(() => import('./FrameWorld3D'));

/** LiDAR scan of a native frame (A2D2 NPZ). Kept briefly in memory only; never persisted. */
export const frameLidarQuery = (path: string) => ({
  queryKey: ['frame-lidar', path] as const,
  staleTime: Infinity,
  gcTime: 30_000,
  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const url = path + '/lidar';
    const response = await fetch(url, { signal });
    if (!response.ok) throw await toApiError(response, url);
    return readNpzPoints(await response.arrayBuffer());
  },
});

let webgl: boolean | undefined;
/** WebGL availability (false in jsdom and in browsers with WebGL disabled → the 2D plan view is shown). */
export function canRender3d(): boolean {
  if (webgl !== undefined) return webgl;
  if (typeof WebGLRenderingContext === 'undefined') return (webgl = false);
  try {
    const canvas = document.createElement('canvas');
    webgl = !!canvas.getContext('webgl2');
  } catch { webgl = false; }
  return webgl;
}

export interface PanelPrediction { index: number; name: string; selected: boolean; deleted: boolean }

export function World3DPanel({ path, nextPath, lidar, truth, labels, predictions, imageHeight, names, onPick, onClear, fallback }: {
  path: string; nextPath: string | null; lidar: boolean;
  truth: NativeBox[]; labels: readonly Label3dSource[] | undefined; predictions: PanelPrediction[]; imageHeight: number;
  names: boolean; onPick?: (index: number, additive: boolean) => void; onClear?: () => void;
  /** Shown instead when WebGL is unavailable. */
  fallback: ReactNode;
}) {
  const [rendererFailed, setRendererFailed] = useState(false);
  const onUnavailable = useCallback(() => setRendererFailed(true), []);
  const enabled = !rendererFailed && canRender3d();
  const client = useQueryClient();
  const scan = useQuery({ ...frameLidarQuery(path), enabled: enabled && lidar });
  useEffect(() => {
    if (enabled && lidar && nextPath && scan.isSuccess) void client.prefetchQuery(frameLidarQuery(nextPath));
  }, [enabled, lidar, nextPath, scan.isSuccess, client]);

  const corners = useMemo(() => predictionCorners(labels, imageHeight), [labels, imageHeight]);
  const boxes = useMemo<WorldBox[]>(() => [
    ...truth.flatMap((b, i) => b.cuboid ? [{ key: 'gt' + i, kind: 'gt' as const, name: b.name, corners: b.cuboid }] : []),
    ...predictions.flatMap(p => {
      const c = corners.get(p.index);
      return c ? [{ key: 'pred' + p.index, kind: 'pred' as const, name: p.name, corners: c.corners, index: p.index, selected: p.selected, deleted: p.deleted }] : [];
    }),
  ], [truth, predictions, corners]);
  if (!enabled) return <>{fallback}</>;

  const estimated = predictions.some(p => corners.get(p.index)?.estimated);
  const missing = predictions.filter(p => !corners.has(p.index)).length;
  const points = scan.data ?? null;
  const notes: ReactNode[] = [];
  if (lidar && scan.isPending) notes.push(<span key="l">LiDAR 점군 불러오는 중…</span>);
  if (lidar && scan.isError) notes.push(<span key="e">점군을 불러오지 못했어요. <button type="button" className="w3-retry" onClick={() => void scan.refetch()}>다시 시도</button></span>);
  if (!lidar) notes.push(<span key="n">LiDAR가 없는 데이터라 박스만 표시해요.</span>);
  if (estimated) notes.push(<span key="s">이전에 생성된 라벨이라 박스 높이를 이미지 투영으로 추정했어요. 다시 생성하면 정확한 3D 위치로 표시돼요.</span>);
  if (missing) notes.push(<span key="m">3D 정보가 없는 예측 {missing}개는 표시하지 않았어요.</span>);
  const label = `3D 장면 · ${points ? `점 ${(points.length / 3).toLocaleString()}개 · ` : ''}GT ${boxes.length - boxes.filter(b => b.kind === 'pred').length}개 · 예측 ${boxes.filter(b => b.kind === 'pred').length}개`;
  return <Suspense fallback={<div className="native-bev world3d"><div className="w3-status" role="status">3D 화면 준비 중…</div></div>}>
    <FrameWorld3D points={points} boxes={boxes} names={names} onPick={onPick} onClear={onClear} label={label} onUnavailable={onUnavailable}>
      {notes.length > 0 && <div className="w3-notes" role="status">{notes}</div>}
    </FrameWorld3D>
  </Suspense>;
}

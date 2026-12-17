import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { describeError, getJson, requestJson } from '@/api/http';
import type { ReviewReason } from './reviewModel';

export interface FrameLabel {
  name: string; score: number; box: [number, number, number, number]; footprint?:[number,number][];
  projectedCorners?: [number,number][];
  /** Camera-view cuboid corners (x forward, y left, z up; m) in canonical order. Results stored before 2026-12-04 omit it. */
  corners3d?: number[][];
  worldBox?: { size?: number[] };
}
interface Prediction {
  width: number; height: number; labels: FrameLabel[]; elapsedSeconds: number;
  isKeyframe?: boolean;
  parkingTrackIds?: number[];
  geometryVersion?: number;
  scene3d?: {keyframes:number; boxes:number; elapsedSeconds:number; fps:number; maxGapSeconds:number; runId:string};
  evaluation?: {metric:string; recall?:number|null; precision?:number|null; meanIoU?:number|null; meanCenterErrorM?:number|null; gt?:number};
}
/** Saved review of the stored result (GET …/label `review`, null without a result). Older servers omit it. */
export interface FrameReviewDto { resultKey: string; version: number; deleted: Array<{index: number; reason: ReviewReason | null}>; staleCount: number }
export interface SavedReviewDto extends FrameReviewDto { applied: number }
export interface ReviewChangeDto { index: number; deleted: boolean; reason?: ReviewReason }
export interface State { frameId?: number; status: 'IDLE' | 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED'; errorCode: string | null; result: Prediction | null; review?: FrameReviewDto | null }
const working = (state?: State) => state?.status === 'PENDING' || state?.status === 'RUNNING';

export function useCatalogPrediction(path: string | null, scenePath: string | null = null) {
  const key = ['catalog-frame-label', path];
  const client = useQueryClient();
  type Progress = {total:number; completed:number; pending:number; running:number; failed:number};
  const sceneKey=['catalog-scene-label',scenePath];
  const scene=useQuery({queryKey:sceneKey,enabled:!!scenePath,queryFn:({signal})=>getJson<Progress>(scenePath+'/label',signal),
    refetchInterval: ({state}) => state.data && (state.data.running || state.data.pending) ? 2000 : false});
  const launchScene=useMutation({mutationFn:async (target:string)=>(await requestJson<Progress>(target+'/label',{method:'POST'})).data,
    onSuccess:(data,target)=>client.setQueryData(['catalog-scene-label',target],data)});
  const job = useQuery({queryKey: [...key,scene.data?.completed,scene.data?.failed], enabled: !!path, queryFn: ({signal}) => getJson<State>(path + '/label', signal),
    refetchInterval: query => working(query.state.data) ? 2000 : false});
  const start = useMutation({mutationFn: async (framePath: string) =>
    (await requestJson<State>(framePath + '/label', {method: 'POST'})).data,
    onSuccess: (state, framePath) => client.setQueryData(['catalog-frame-label', framePath,undefined,undefined], state)});
  return {state: job.data, progress:scene.data, busy: working(job.data) || !!(scene.data?.pending || scene.data?.running) ||
    (launchScene.isPending && launchScene.variables===scenePath) || (start.isPending && start.variables === path),
    error: job.error ?? scene.error ?? (launchScene.variables===scenePath ? launchScene.error : null) ?? (start.variables === path ? start.error : null),
    start: () => { if (scenePath) launchScene.mutate(scenePath); else if (path) start.mutate(path); }};
}

/** PUT …/label/review. On success every cached state of this frame (the key carries scene progress) gets the new review. */
export function useSaveReview() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({path, body}: {path: string; body: {resultKey: string; expectedVersion: number; changes: ReviewChangeDto[]}}) =>
      (await requestJson<SavedReviewDto>(path + '/label/review', {method: 'PUT', body})).data,
    onSuccess: (saved, {path}) => {
      const {applied: _applied, ...review} = saved;
      client.setQueriesData<State>({queryKey: ['catalog-frame-label', path]}, old =>
        old?.review && old.review.resultKey === review.resultKey && old.review.version <= review.version ? {...old, review} : old);
    },
  });
}

/** Latest label state of one frame, bypassing the progress-keyed cache (conflict handling). */
export async function fetchFrameLabel(path: string) {
  return getJson<State>(path + '/label');
}

export function PredictionControls({job, name, lidar, sceneFrames}: {
  job: ReturnType<typeof useCatalogPrediction>; name: string; lidar: boolean; sceneFrames?: number;
}) {
  const state = job.state;
  const result = state?.result;
  return <section className="group" aria-label="라벨 생성">
    <h3 className="group-title">라벨 생성</h3>
    <div className="form">
      <div className="form-row"><span className="row-label">대상</span><strong className="row-value">{name}</strong></div>
      <div className="form-row"><span className="row-label">범위</span><span className="row-value">{!lidar && sceneFrames===1 ? '선택한 사진 1장' : sceneFrames ? '선택한 씬의 '+sceneFrames+'프레임' : lidar ? '선택한 프레임이 속한 주행 구간 1개' : '선택한 프레임 1장'}</span></div>
      <div className="form-row"><span className="row-label">모델</span><span className="row-value">{lidar ? 'KISS-ICP → VESPA 8class' : 'UniDepth V2 → VESPA 8class'}</span></div>
      <div className="form-row"><span className="row-label">결과</span><span className="row-value">{lidar ? '실측 LiDAR 기반 3D 박스' : '프레임별 카메라 좌표계의 추정 3D 박스'}</span></div>
    </div>
    {result && <p className="notice" role="status">{result.scene3d
      ? `3D 예측 완료 · ${result.scene3d.keyframes}키프레임 · 박스 ${result.scene3d.boxes}개 · ${result.scene3d.elapsedSeconds.toFixed(1)}초`
      : `기존 2D 예측 · 객체 ${result.labels.length}개 · ${result.elapsedSeconds.toFixed(1)}초`}</p>}
    {job.progress && <p role="status">씬 3D 라벨 {job.progress.completed} / {job.progress.total}프레임 완료{job.progress.failed>0 && ' · 실패 '+job.progress.failed+'개'}</p>}
    {(sceneFrames ? job.progress?.completed!==sceneFrames : result?.geometryVersion!==2) &&
      <button className="btn primary wide" disabled={!state || (sceneFrames!==undefined && !job.progress) || job.busy} onClick={job.start}>
        {job.busy ? '3D 라벨 생성 중…' : state?.status==='FAILED' || job.progress?.failed ? '3D 라벨 생성 다시 시도' : '3D 라벨 생성하기'}</button>}
    {state?.status === 'FAILED' && <p className="notice notice--err" role="alert">라벨 생성 실패 · {state.errorCode}</p>}
    {job.error != null && <p className="notice notice--err" role="alert">{describeError(job.error)}</p>}
    {result?.isKeyframe === false && <p>이 프레임은 씬 추론에서 선택된 키프레임에 포함되지 않았어요.</p>}
    {lidar && result?.parkingTrackIds && <p role="status">
      {result.parkingTrackIds.length
        ? '주차 방향 자동 보정 · '+result.parkingTrackIds.length+'개 (트랙 '+result.parkingTrackIds.join(', ')+'). 차량의 앞뒤는 확인해 주세요.'
        : '이 프레임에서는 주차 방향을 보정한 박스가 없습니다.'}
    </p>}
    {result?.evaluation && <div className="form" aria-label="정답 비교">
      <p className="row-label">정답 비교 · 자동 라벨 원본 기준 (검수 삭제 미반영)</p>
      {result.evaluation.gt != null && <p>평가 대상 GT {result.evaluation.gt}개</p>}
      {result.evaluation.meanCenterErrorM != null && <p>3D 중심 오차 평균 {result.evaluation.meanCenterErrorM.toFixed(2)} m</p>}
      {result.evaluation.precision != null && <p>정밀도 {(result.evaluation.precision*100).toFixed(1)}%</p>}
      {result.evaluation.recall != null && <p>재현율 {(result.evaluation.recall*100).toFixed(1)}%</p>}
      {result.evaluation.meanIoU != null && <p>자동차·보행자 마스크 평균 IoU {(result.evaluation.meanIoU*100).toFixed(1)}%</p>}
    </div>}
    {!lidar && <p>사진 한 장에서 깊이를 추정해요. 객체 속도를 측정하려면 시간과 위치가 동기화된 연속 관측이 필요해요.</p>}
  </section>;
}

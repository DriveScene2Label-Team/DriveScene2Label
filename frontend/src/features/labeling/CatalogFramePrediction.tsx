import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { describeError, getJson, requestJson } from '@/api/http';

export interface FrameLabel {
  name: string; score: number; box: [number, number, number, number]; footprint?:[number,number][];
}
interface Prediction {
  width: number; height: number; labels: FrameLabel[]; elapsedSeconds: number;
  isKeyframe?: boolean;
  scene3d?: {keyframes:number; boxes:number; elapsedSeconds:number; fps:number; maxGapSeconds:number; runId:string};
  evaluation?: {metric:string; recall?:number|null; precision?:number|null; meanIoU?:number|null; gt?:number};
}
interface State { status: 'IDLE' | 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED'; errorCode: string | null; result: Prediction | null }
const working = (state?: State) => state?.status === 'PENDING' || state?.status === 'RUNNING';

export function useCatalogPrediction(path: string | null) {
  const key = ['catalog-frame-label', path];
  const client = useQueryClient();
  const job = useQuery({queryKey: key, enabled: !!path, queryFn: ({signal}) => getJson<State>(path + '/label', signal),
    refetchInterval: query => working(query.state.data) ? 2000 : false});
  const start = useMutation({mutationFn: async (framePath: string) =>
    (await requestJson<State>(framePath + '/label', {method: 'POST'})).data,
    onSuccess: (state, framePath) => client.setQueryData(['catalog-frame-label', framePath], state)});
  return {state: job.data, busy: working(job.data) || (start.isPending && start.variables === path),
    error: job.error ?? (start.variables === path ? start.error : null), start: () => { if (path) start.mutate(path); }};
}

export function PredictionControls({job, name, lidar, version}: {
  job: ReturnType<typeof useCatalogPrediction>; name: string; lidar: boolean; version: string;
}) {
  const state = job.state;
  const result = state?.result;
  return <section className="group" aria-label="라벨 생성">
    <h3 className="group-title">라벨 생성</h3>
    <div className="form">
      <div className="form-row"><span className="row-label">대상</span><strong className="row-value">{name}</strong></div>
      <div className="form-row"><span className="row-label">범위</span><span className="row-value">{lidar ? '선택한 프레임이 속한 주행 구간 1개' : '선택한 프레임 1장'}</span></div>
      <div className="form-row"><span className="row-label">모델</span><span className="row-value">{lidar ? 'KISS-ICP → VESPA 8class' : 'Grounding DINO + SAM'}</span></div>
      <div className="form-row"><span className="row-label">결과</span><span className="row-value">{lidar ? '실측 LiDAR 기반 3D 박스' : '카메라 2D 박스'}</span></div>
    </div>
    {result ? <p className="notice" role="status">{result.scene3d
      ? `3D 예측 완료 · ${result.scene3d.keyframes}키프레임 · 박스 ${result.scene3d.boxes}개 · ${result.scene3d.elapsedSeconds.toFixed(1)}초`
      : `예측 완료 · 객체 ${result.labels.length}개 · ${result.elapsedSeconds.toFixed(1)}초`}</p>
      : <button className="btn primary wide" disabled={!state || job.busy} onClick={job.start}>
        {state?.status === 'RUNNING' ? '라벨 생성 중…' : job.busy ? 'GPU 대기 중…' : state?.status === 'FAILED' ? '라벨 생성 다시 시도' : '라벨 생성하기'}</button>}
    {state?.status === 'FAILED' && <p className="notice notice--err" role="alert">라벨 생성 실패 · {state.errorCode}</p>}
    {job.error != null && <p className="notice notice--err" role="alert">{describeError(job.error)}</p>}
    {result?.isKeyframe === false && <p>이 프레임은 씬 추론에서 선택된 키프레임에 포함되지 않았어요.</p>}
    {result?.evaluation && <div className="form" aria-label="정답 비교">
      {result.evaluation.gt != null && <p>평가 대상 GT {result.evaluation.gt}개</p>}
      {result.evaluation.precision != null && <p>정밀도 {(result.evaluation.precision*100).toFixed(1)}%</p>}
      {result.evaluation.recall != null && <p>재현율 {(result.evaluation.recall*100).toFixed(1)}%</p>}
      {result.evaluation.meanIoU != null && <p>자동차·보행자 마스크 평균 IoU {(result.evaluation.meanIoU*100).toFixed(1)}%</p>}
    </div>}
    <div className="group native-scene-input"><h3 className="group-title">씬 3D 라벨링</h3>
      <strong>{lidar ? '실측 LiDAR · KISS-ICP' : '카메라 전용 · UniDepth V2 + DROID-SLAM'}</strong>
      <p>{version === 'camvid-segnet' ? '이 CamVid 표본은 이미지와 마스크만 제공합니다. 카메라 보정값과 시간순 연속 촬영분이 필요합니다.'
        : version === 'kitti-object-camera' ? 'KITTI Object의 프레임 번호는 연속 주행 시각을 나타내지 않습니다. DROID-SLAM에는 보정값과 실제 촬영 시각이 있는 연속 영상이 필요합니다.'
        : '전방 카메라의 보정값과 촬영 시각으로 실측 점군을 정렬하고, 주행 구간에서 선택된 키프레임의 3D 박스를 생성합니다.'}</p>
      <a className="link" href="/uploads">동기화 센서 ZIP 업로드</a>
    </div>
  </section>;
}

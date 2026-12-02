import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { describeError, getJson, requestJson } from '@/api/http';

interface Label { name: string; score: number; box: [number, number, number, number]; lidarPoints?: number; medianRangeM?: number | null }
interface Prediction { width: number; height: number; labels: Label[]; elapsedSeconds: number }
interface State { status: 'IDLE' | 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED'; errorCode: string | null; result: Prediction | null }
const working = (state?: State) => state?.status === 'PENDING' || state?.status === 'RUNNING';

export function CatalogFramePrediction({base, frame, lidar}: {base: string; frame: number; lidar: boolean}) {
  const path = base + '/' + frame;
  const key = ['catalog-frame-label', path];
  const client = useQueryClient();
  const job = useQuery({queryKey: key, queryFn: ({signal}) => getJson<State>(path + '/label', signal),
    refetchInterval: query => working(query.state.data) ? 2000 : false});
  const start = useMutation({mutationFn: async () => (await requestJson<State>(path + '/label', {method: 'POST'})).data,
    onSuccess: state => client.setQueryData(key, state)});
  const current = job.data;
  const result = current?.result;
  return <div className="frame-prediction">
    <h3>이 프레임 자동 라벨링</h3>
    <p>{lidar ? 'VESPA가 이미지에서 찾은 객체와 마스크 안의 실측 LiDAR 거리' : 'VESPA가 이미지에서 찾은 객체의 2D 박스'}</p>
    {current && ['IDLE','FAILED'].includes(current.status) && <button className="btn primary" disabled={start.isPending}
      onClick={() => start.mutate()}>{current.status === 'FAILED' ? '라벨 생성 다시 시도' : '이 프레임 라벨 생성'}</button>}
    {working(current) && <p role="status">{current?.status === 'PENDING' ? 'GPU 대기 중' : 'GPU 라벨 생성 중'}</p>}
    {current?.status === 'FAILED' && <p role="alert">라벨 생성에 실패했어요. {current.errorCode}</p>}
    {(job.isError || start.isError) && <p role="alert">{describeError(start.error ?? job.error)}</p>}
    {result && <><p role="status">예측 완료 · 객체 {result.labels.length}개 · {result.elapsedSeconds.toFixed(1)}초</p>
      <div className="camera-frame-preview"><img src={path + '/image'} alt="예측 대상 원본" />
        <svg viewBox={`0 0 ${result.width} ${result.height}`} role="img" aria-label="객체별 예측 박스">
          {result.labels.map((label, i) => <g key={i}><rect x={label.box[0]} y={label.box[1]} width={label.box[2]-label.box[0]}
            height={label.box[3]-label.box[1]} fill="none" stroke="#00efc6" strokeWidth="2" vectorEffect="non-scaling-stroke"/>
            <title>{label.name}</title></g>)}
        </svg></div>
      {result.labels.length > 0 && <ul>{result.labels.map((label, i) => <li key={i}>{label.name} · {(label.score * 100).toFixed(0)}점
        {lidar && (label.medianRangeM != null ? ` · 중앙 거리 ${label.medianRangeM.toFixed(1)} m (${label.lidarPoints}점)` : ' · 투영된 LiDAR 점 없음')}</li>)}</ul>}
    </>}
  </div>;
}

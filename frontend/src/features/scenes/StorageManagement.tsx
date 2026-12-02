import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import { registeredLibraryQuery, type RegisteredDataset } from './registeredLibrary';
import { describeError, getJson, requestJson } from '@/api/http';
import { toast } from '@/stores/toast';
import './storageManagement.css';

type Usage = {usedBytes: number; reservedBytes: number; limitBytes: number};
const gb = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 3});
export function formatStorageBytes(bytes: number) {
  if (bytes > 0 && bytes < 1_000_000) return gb.format(bytes / 1000) + ' KB';
  if (bytes > 0 && bytes < 100_000_000) return gb.format(bytes / 1_000_000) + ' MB';
  return gb.format(bytes / 1_000_000_000) + ' GB';
}
export function StorageUsage() {
  const usage = useQuery({queryKey: ['myStorage'], queryFn: ({signal}) => getJson<Usage>('/api/me/storage', signal), refetchInterval: 30_000});
  const data = usage.data;
  return <section className="storage-usage" aria-label="사용 정보">
    <strong>내 저장 공간</strong>
    {data ? <>
      <span>{formatStorageBytes(data.usedBytes)} / {formatStorageBytes(data.limitBytes)}</span>
      <progress aria-label="내 저장 공간 사용량" value={data.usedBytes} max={data.limitBytes} />
      {data.reservedBytes > 0 && <small>업로드 예약 {formatStorageBytes(data.reservedBytes)}</small>}
    </> : <span>{usage.isError ? '사용량을 불러오지 못했어요' : '사용량 확인 중…'}</span>}
  </section>;
}

type DeleteProps = {datasetId: number; sceneId?: number; name: string; onDeleted?: () => void};
export function useRemovingDatasets() {
  return useMutationState({filters:{mutationKey:['remove-dataset'],status:'pending'},
    select:mutation=>Number(mutation.options.mutationKey?.[1])});
}
export function DeleteDataButton({datasetId, sceneId, name, onDeleted}: DeleteProps) {
  const client = useQueryClient();
  const label = sceneId == null ? '데이터 삭제' : '씬 삭제';
  const mutation = useMutation({
    mutationKey: sceneId == null ? ['remove-dataset',datasetId] : ['remove-scene',sceneId],
    mutationFn: () => requestJson('/api/datasets/' + datasetId + (sceneId == null ? '?defer=true' : '/scenes/' + sceneId), {method: 'DELETE'}),
    onSuccess: async () => {
      if (sceneId == null) {
        client.setQueryData<RegisteredDataset[]>(registeredLibraryQuery().queryKey, rows=>rows?.filter(d=>d.id!==datasetId));
        try { localStorage.setItem('ds2l.datasetRemoved',String(datasetId)); } catch { /* Server visibility is authoritative. */ }
      }
      await client.invalidateQueries();
      onDeleted?.();
      toast(name + (sceneId == null ? ' 삭제 요청을 접수했어요.' : ' 삭제 완료'));
    },
    onError: (error) => toast(describeError(error)),
  });
  function confirmDelete() {
    const detail = sceneId == null ? '데이터셋 전체와 소속 씬, 라벨, 업로드 보관 파일을 영구 삭제합니다.'
      : '이 씬의 프레임과 등록된 라벨, 편집 이력을 영구 삭제합니다. 데이터셋 원본 압축은 보관됩니다.';
    if (window.confirm(name + '\n' + detail + '\n삭제할까요?')) mutation.mutate();
  }
  return <button type="button" className="btn sm storage-delete" disabled={mutation.isPending} onClick={confirmDelete}
    aria-label={name + ' ' + label}>{mutation.isPending ? '삭제 중…' : label}</button>;
}

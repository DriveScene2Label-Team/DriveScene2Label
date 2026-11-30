import { isApiError, requestJson, toApiError } from '@/api/http';

export type Transfer = { loaded: number; total: number; bytesPerSecond: number };
export type UploadResult = { catalog_id: string; family: string; frame_count?: number; scene_count?: number; created: boolean };
export type UploadJob = {
  id: string; status: string; phase: string; family: string | null; size_bytes: number; chunk_bytes: number;
  received_bytes: number; parts: Record<string, string>; error: string | null; result: UploadResult | null;
  metrics: Record<string, unknown>;
};
export type UploadMeasurement = { total_seconds: number; transfer_seconds: number; processing_wait_seconds: number; sent_bytes: number; reused_bytes: number };
export type CompletedUpload = { result: UploadResult; metrics: Record<string, unknown>; measurement: UploadMeasurement };
const base = '/api/data-catalog/uploads';
const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const hashBytes = async (bytes: ArrayBuffer) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(v => v.toString(16).padStart(2, '0')).join('');

function sendPart(id: string, index: number, bytes: Blob, hash: string, progress: (loaded: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${base}/${id}/parts/${index}`);
    xhr.timeout = 120_000;
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.setRequestHeader('X-Chunk-SHA256', hash);
    xhr.upload.onprogress = event => progress(Math.min(event.loaded, bytes.size));
    xhr.onerror = xhr.ontimeout = () => reject(new Error('전송 연결이 끊겼습니다. 같은 파일로 다시 시도하면 검증된 조각을 이어서 전송합니다.'));
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else void toApiError(new Response(xhr.responseText, { status: xhr.status }), base).then(reject, reject);
    };
    xhr.send(bytes);
  });
}

export async function uploadCatalog(file: File, progress: (value: Transfer) => void, processing: (job: UploadJob) => void): Promise<CompletedUpload> {
  const start = performance.now();
  // This only finds a candidate session. Every chunk, including the middle, is hashed before reuse.
  const fingerprint = await hashBytes(await new Blob([file.slice(0,65536),file.slice(-65536)]).arrayBuffer());
  const storageKey = `ds2l.catalog-upload.v1.${file.size}.${fingerprint}`;
  let previous: string | null = null;
  try { previous = localStorage.getItem(storageKey); } catch { /* Optional resume hint. */ }
  let job: UploadJob | null = null;
  if (previous && /^[0-9a-f]{32}$/.test(previous)) {
    try { job = (await requestJson<UploadJob>(`${base}/${previous}`)).data; }
    catch(error) { if (!isApiError(error) || error.status !== 404) throw error; }
  }
  if (!job) {
    job = (await requestJson<UploadJob>(base,{method:'POST',body:{filename:file.name,size_bytes:file.size}})).data;
    try { localStorage.setItem(storageKey,job.id); } catch { /* Optional resume hint. */ }
  }
  const uploadId = job.id, chunkBytes = job.chunk_bytes, parts = job.parts, currentStatus = job.status;
  let sent = 0, reused = 0, nextIndex = 0;
  const loaded = new Map<number,number>();
  const report = () => progress({loaded:[...loaded.values()].reduce((a,b) => a+b,0),total:file.size,bytesPerSecond:sent/Math.max((performance.now()-start)/1000,.001)});
  let failed = false;
  const outcomes = await Promise.allSettled(Array.from({length:4},async () => {
    try { while (!failed && nextIndex*chunkBytes < file.size) {
      const index = nextIndex++;
      const chunk = file.slice(index*chunkBytes,Math.min((index+1)*chunkBytes,file.size));
      const hash = await hashBytes(await chunk.arrayBuffer());
      if (parts[String(index)]) {
        if (parts[String(index)] !== hash) throw new Error('기존 업로드와 파일 내용이 다릅니다. 다른 파일을 섞어서 이어 올릴 수 없습니다.');
        reused += chunk.size;
      } else {
        if (currentStatus !== 'RECEIVING') throw new Error('기존 업로드와 파일 내용이 다릅니다. 파일을 확인해 주세요.');
        for (let attempt = 0; ; attempt++) {
          try { await sendPart(uploadId,index,chunk,hash,n => {loaded.set(index,n);report();});break; }
          catch(error) { if (attempt >= 2 || (isApiError(error) && !error.transient)) throw error;await delay(500*(attempt+1)); }
        }
        sent += chunk.size;
      }
      loaded.set(index,chunk.size);report();
    } } catch(error) { failed=true;throw error; }
  }));
  const failure = outcomes.find(outcome => outcome.status === 'rejected');
  if (failure?.status === 'rejected') throw failure.reason;
  const transferred = performance.now();
  if (job.status === 'RECEIVING' || job.status === 'FAILED') job = (await requestJson<UploadJob>(`${base}/${uploadId}/complete`,{method:'POST',body:{}})).data;
  processing(job);
  const deadline = performance.now()+3_700_000;
  while (job.status === 'QUEUED' || job.status === 'PROCESSING') {
    if (performance.now()>deadline) throw new Error('처리 대기 시간이 초과되었습니다. 같은 파일로 기존 작업을 확인할 수 있습니다.');
    await delay(750);job=(await requestJson<UploadJob>(`${base}/${uploadId}`)).data;processing(job);
  }
  if (job.status !== 'COMPLETED' || !job.result) throw new Error(job.error || '데이터 등록을 완료하지 못했습니다.');
  const end=performance.now();
  const measurement={total_seconds:(end-start)/1000,transfer_seconds:(transferred-start)/1000,processing_wait_seconds:(end-transferred)/1000,sent_bytes:sent,reused_bytes:reused};
  try { localStorage.removeItem(storageKey);localStorage.setItem('ds2l.lastCatalogUploadMeasurement',JSON.stringify({uploadId,...measurement})); } catch { /* Optional diagnostics. */ }
  void requestJson(`${base}/${uploadId}/metrics`,{method:'POST',body:measurement}).catch(() => { /* Server stages remain recorded. */ });
  return {result:job.result,metrics:job.metrics,measurement};
}

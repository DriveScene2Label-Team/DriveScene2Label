import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { uploadCatalog, type Transfer, type CompletedUpload, type UploadJob } from './catalogUpload';
import { uploadChunks, type UploadedDataset } from './chunkedUpload';
import { searchUrl } from '@/app/urls';

const stageLabels: Record<string,string> = {validation_seconds:'압축·형식 검증',s3_upload_seconds:'S3 업로드',s3_verify_seconds:'S3 재조회 검증',s3_store_verify_seconds:'S3 저장·검증',database_seconds:'DB 등록',processing_seconds:'서버 처리 전체',nuscenes_import_seconds:'nuScenes 기존 적재 처리'};
export function DatasetUpload({disabled, spring = false}: {disabled: boolean; spring?: boolean}) {
  const client=useQueryClient();
  const [files,setFiles]=useState<File[]>([]);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [completed,setCompleted]=useState<CompletedUpload|null>(null);
  const [dataset,setDataset]=useState<UploadedDataset|null>(null);
  const [processing,setProcessing]=useState(false);
  const [job,setJob]=useState<UploadJob|null>(null);
  const [transfer,setTransfer]=useState<Transfer|null>(null);
  const [elapsed,setElapsed]=useState(0);
  useEffect(() => {
    if (!busy) return;
    const start=Date.now();
    const timer=window.setInterval(() => setElapsed(Math.floor((Date.now()-start)/1000)),1000);
    const keepPage=(event: BeforeUnloadEvent) => {event.preventDefault();event.returnValue='';};
    window.addEventListener('beforeunload',keepPage);
    return () => {window.clearInterval(timer);window.removeEventListener('beforeunload',keepPage);};
  },[busy]);
  const upload=async () => {
    const first = files[0];
    if (!first) return;
    if (files.length > 100_000 || files.reduce((sum,file)=>sum+file.size,0)>5_000_000_000) {
      setError('한 번에 파일 10만 개, 5GB까지 올릴 수 있어요.');return;
    }
    const archive = /\.(zip|tgz|tar\.gz)$/i.test(first.name);
    if (!spring && !archive) {setError('ZIP, TGZ 또는 TAR.GZ 파일을 선택해 주세요.');return;}
    setBusy(true);setError('');setCompleted(null);setDataset(null);setProcessing(false);setJob(null);setTransfer(null);setElapsed(0);
    try {
      const file = spring && !(files.length===1 && archive)
        ? await (await import('./bundleUpload')).bundleUpload(files) : first;
      if (!file.size || file.size>5_000_000_000) throw new Error('비어 있지 않은 5GB 이하 파일을 선택해 주세요.');
      if (spring) {
        const registered = await uploadChunks(file,setTransfer,() => setProcessing(true));
        await client.invalidateQueries({queryKey:['datasets'],refetchType:'all'});
        setDataset(registered);
      } else {
        setCompleted(await uploadCatalog(file,setTransfer,setJob));
        await Promise.all([client.invalidateQueries({queryKey:['data-catalog']}),client.invalidateQueries({queryKey:['datasets']})]);
      }
    } catch(e) {setError(e instanceof Error ? e.message : '데이터 업로드에 실패했습니다.');}
    finally {setBusy(false); if(spring) void client.invalidateQueries({queryKey:['myStorage']});}
  };
  return <section className="dataset-upload" aria-label="원본 데이터 업로드">
    <h2>원본 데이터 업로드</h2>
    <p className="muted">nuScenes · 센서 ZIP · CamVid · KITTI · A2D2</p>
    <p className="small">{spring ? '압축 파일이나 사진·라벨 등 개별 파일을 함께 선택하세요. 최대 5GB.' : 'ZIP · TGZ · TAR.GZ · 최대 5GB.'}</p>
    <input aria-label="원본 데이터 압축 파일" type="file" multiple={spring} accept={spring ? undefined : '.zip,.tgz,.tar.gz,application/zip,application/gzip'} disabled={disabled||busy}
      onChange={e => {setFiles(Array.from(e.currentTarget.files??[]));setError('');setCompleted(null);setDataset(null);}} />
    {spring && <label className="small">폴더 구조 유지 <input aria-label="원본 데이터 폴더" type="file" multiple
      {...{webkitdirectory:''}} disabled={disabled||busy}
      onChange={e => {setFiles(Array.from(e.currentTarget.files??[]));setError('');setCompleted(null);setDataset(null);}} /></label>}
    <button className="btn primary wide" disabled={!files.length||disabled||busy} onClick={() => void upload()}>{busy ? (job || processing ? '데이터 등록 중…' : '파일 준비·전송 중…') : '데이터 업로드'}</button>
    {busy && <div role="status">
      {processing ? <p>전송을 마쳤습니다. 서버에서 데이터셋을 준비하고 있습니다.</p> : job ? <p>{job.family && job.family+' 형식 확인 · '}{job.phase}</p> : <>
        <progress aria-label="파일 전송 진행률" max={100} value={transfer ? Math.floor(transfer.loaded/transfer.total*100) : 0}/>
        <p>파일 전송 {transfer ? Math.floor(transfer.loaded/transfer.total*100) : 0}%{transfer && ' · '+(transfer.loaded/1_000_000).toFixed(1)+' / '+(transfer.total/1_000_000).toFixed(1)+' MB'}</p>
      </>}
      <p className="muted small">경과 {elapsed}초{!spring && ' · 전송, S3 저장, DB 등록 시간을 따로 기록합니다.'}</p>
    </div>}
    {error && <p className="notice notice--err" role="alert">{error}</p>}
    {dataset && <div className="upload-complete" role="status">
      {dataset.version === 'inferred-files' ? <>
        <p>파일을 등록했습니다. 자동으로 읽은 구조와 연결을 확인할 수 있어요.</p>
        <Link className="btn primary" to={'/datasets/'+dataset.datasetId+'/schema'}>자동 인식 결과 열기</Link>
      </> : ['camvid-segnet','kitti-object-camera','a2d2-front'].includes(dataset.version ?? '') ? <>
        <p>데이터셋을 등록했습니다.</p>
        <Link className="btn primary" to={'/datasets/'+dataset.datasetId+'/frames'}>등록된 프레임 열기</Link>
      </> : <><p>{dataset.sceneCount}개 씬을 등록했습니다.</p>
        <Link className="btn primary" to={searchUrl(dataset.datasetId)}>등록된 씬 열기</Link></>}
    </div>}
    {completed && <div className="upload-complete" role="status">
      <p><b>{completed.result.family}</b> · {completed.result.created ? '데이터셋을 등록했습니다.' : '동일한 파일이 등록되어 있어 기존 데이터셋에 연결했습니다.'}</p>
      <p>{completed.result.scene_count!=null ? completed.result.scene_count+'개 씬' : completed.result.frame_count+'개 프레임'} · 전체 {completed.measurement.total_seconds.toFixed(2)}초</p>
      <Link className="btn primary" to={'/datasets/'+completed.result.catalog_id}>등록된 데이터셋 열기</Link>
      <details><summary>업로드 시간 확인</summary>
        <p>PC → 로컬 서버 {completed.measurement.transfer_seconds.toFixed(2)}초 · 등록 대기 {completed.measurement.processing_wait_seconds.toFixed(2)}초</p>
        {Object.entries(completed.metrics).filter(([key,value]) => key.endsWith('_seconds')&&typeof value==='number').map(([key,value]) => <p key={key}>{stageLabels[key]??key}: {(value as number).toFixed(2)}초</p>)}
        <p className="muted small">전체 시간에는 요청·대기가 포함됩니다. 서버 전체와 세부 단계는 겹치므로 더하지 않습니다.</p>
      </details>
    </div>}
    <details className="disclosure"><summary>지원 구조 · 데이터 원본</summary>
      <ul>
        {spring && <><li>CamVid는 train과 trainannot에 이름이 같은 PNG 사진·마스크를 넣으세요. val과 test도 지원합니다.</li>
        <li>KITTI 카메라 세트는 training/image_2와 training/calib에 같은 번호의 PNG와 보정 TXT를 넣으세요. GT가 있으면 label_2도 함께 넣으세요.</li></>}
        <li>센서 ZIP에는 rig.json과 images/채널/시각.jpg를 넣습니다. 실측 점군이 있으면 lidar/도 넣으세요. 서버가 센서 구성에 맞게 변환하고 8종 라벨링을 시작합니다.</li>
        <li><a href="https://www.nuscenes.org/download" target="_blank" rel="noreferrer">nuScenes</a>: 최상위 v1.0-mini 또는 v1.0-trainval 메타데이터, samples/sweeps.</li>
        {!spring && <><li><a href="https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d" target="_blank" rel="noreferrer">KITTI Object</a>: image_2 + calib. label_2·velodyne는 있으면 함께 연결합니다.</li>
        <li><a href="https://a2d2-dataset.github.io/" target="_blank" rel="noreferrer">A2D2</a>: 시퀀스/camera/cam_*와 대응 lidar·label3D.</li>
        <li><a href="https://github.com/alexgkendall/SegNet-Tutorial" target="_blank" rel="noreferrer">CamVid(SegNet)</a>: train/val/test 이미지와 대응 trainannot/valannot/testannot 클래스 ID 마스크.</li></>}
      </ul>
      <p>압축 해제 후 최대 8GiB. {spring ? '일반 사진은 프레임으로 등록하고 라벨 참조가 애매하면 확인 목록에 표시합니다.' : '한 압축 파일에 한 데이터 종류를 넣어 주세요.'}</p>
      <p>끊긴 전송은 같은 파일을 선택해 재시도하세요. nuScenes 형식의 업로드는 원본·기존 정답 라벨을 등록합니다.</p>
    </details>
  </section>;
}

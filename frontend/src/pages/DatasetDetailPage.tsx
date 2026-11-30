import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router';
import { Icon } from '@/components/Icon';
import { MoreMenu } from '@/components/MoreMenu';
import { CatalogGtPreview } from '@/features/cameraCatalog/CatalogGtPreview';
import { CatalogMaskPreview } from '@/features/cameraCatalog/CatalogMaskPreview';
import { datasetDetailQuery, datasetFilesQuery, datasetFrameQuery, formatBytes, labelName, type CatalogFrame } from '@/features/cameraCatalog/datasets';
import { PageState } from '@/features/workspace/WorkspaceToolbar';
import '@/styles/datasetCatalog.css';

export default function DatasetDetailPage() {
  const { catalogId = '' } = useParams();
  const query = useQuery(datasetDetailQuery(catalogId));
  const [tab, setTab] = useState('frames');
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<CatalogFrame | null>(null);
  const fileQuery = useQuery({...datasetFilesQuery(catalogId, offset), enabled: tab === 'files'});
  useEffect(() => { const old = document.title; document.title = `${query.data?.dataset.name ?? '데이터셋'} - DriveScene2Label`; return () => { document.title = old; }; }, [query.data?.dataset.name]);
  if (query.isPending) return <PageState loading />;
  if (query.isError) return <PageState title="데이터셋을 불러오지 못했어요" actions={<><button className="btn" onClick={() => void query.refetch()}>다시 시도</button><Link className="btn" to="/datasets">데이터 목록으로</Link></>} />;
  const { dataset: d, frames, archives, metrics } = query.data;
  return <div className="app app--lib"><header className="toolbar"><div className="tb-left"><Link className="icon-btn" to="/datasets" aria-label="데이터 목록으로"><Icon name="back" /></Link><div className="tb-title"><h1>{d.name}</h1><p className="tb-sub">{d.family} · {d.source_split}</p></div></div><div /><div className="tb-right"><span className="dataset-ready"><Icon name="check" />적재 완료</span><MoreMenu workspace={false} /></div></header>
    <main className="library" id="main"><div className="lib dataset-detail">
      <div className="lib-eyebrow">데이터셋 상세</div><h2 className="lib-title">{d.name}</h2><p className="lib-lead">{d.description}</p>
      <div className="dataset-summary"><div><span>프레임</span><b>{d.frame_count.toLocaleString()}개</b></div><div><span>파일</span><b>{d.file_count.toLocaleString()}개</b></div><div><span>센서</span><b>{d.modalities.map(m => m === 'camera' ? '카메라' : m === 'lidar' ? 'LiDAR' : m).join(' · ')}</b></div><div><span>저장 묶음 용량</span><b>{formatBytes(d.total_bytes)}</b></div></div>
      <div className="lib-bar"><div className="seg" role="tablist" aria-label="데이터셋 상세 탭">{[['frames','프레임·씬'],['files','파일 목록'],['storage','저장·원본 정보']].map(([key,label]) => <button key={key} id={`dataset-tab-${key}`} role="tab" aria-selected={tab === key} aria-controls="dataset-panel" onClick={() => setTab(key!)}>{label}</button>)}</div></div>
      <section id="dataset-panel" role="tabpanel" aria-labelledby={`dataset-tab-${tab}`}>
        {tab === 'frames' && <>
          {d.browse_url ? <div className="dataset-open-panel"><Icon name="cube" /><div><h3>{d.backend === 'nuscenes' ? `${d.sequence_count}개 씬을 확인할 수 있어요` : `${d.frame_count}개 카메라 프레임을 확인할 수 있어요`}</h3><p>기존 작업 화면에서 정답 라벨과 객체 정보를 확인하세요.</p></div><Link className="btn primary" to={d.browse_url}>{d.backend === 'nuscenes' ? '씬 목록 열기' : '프레임 목록 열기'}</Link></div>
          : <><p className="muted small dataset-frame-note">{frames.length}개 프레임 표시 · {d.label_types.map(labelName).join(', ')} · 라벨은 원본 형식으로 보존됩니다.</p>
            <div className="grid">{frames.map(frame => <article className="card" key={frame.id}><button className="card-hit" onClick={() => setSelected(frame)} aria-label={`프레임 ${frame.source_id} 확인`}><span className="card-thumb"><img src={frame.image_url} alt="" loading="lazy" /></span><span className="card-body"><span className="card-name">{frame.source_id}</span><span className="card-desc">{frame.width} × {frame.height}</span><span className="card-meta">{d.family === 'CAMVID' ? `GT 마스크 ${frame.annotation_count}장` : `라벨 ${frame.annotation_count}개`}</span></span></button></article>)}</div>
            {d.frame_count > frames.length && <p className="lib-note">목록에는 첫 {query.data.frames_limit}개 프레임을 표시합니다. 전체 파일은 파일 목록에서 확인할 수 있어요.</p>}</>}
        </>}
        {tab === 'files' && <div className="dataset-files"><div className="dataset-file-intro"><b>원본 파일 {d.file_count.toLocaleString()}개</b><span className="muted small">이미지·센서·라벨·메타데이터</span></div>
          {fileQuery.isPending ? <p className="panel-msg" role="status">파일 목록 불러오는 중</p> : fileQuery.isError ? <p className="panel-msg">파일 목록을 불러오지 못했어요. <button className="btn" onClick={() => void fileQuery.refetch()}>다시 시도</button></p> : <>
            <div className="dataset-table-scroll"><table className="dataset-table"><thead><tr><th>파일 경로</th><th>종류</th><th>크기</th><th>검증</th></tr></thead><tbody>{fileQuery.data.items.map(file => <tr key={file.id}><td><span title={file.path}>{file.path}</span><small>{file.archive ?? '원본 데이터셋 내부 파일'}</small></td><td>{file.kind}</td><td>{formatBytes(file.size_bytes)}</td><td title={file.sha256 ?? undefined}>{file.sha256 ? 'SHA-256' : '—'}</td></tr>)}</tbody></table></div>
            <div className="dataset-pagination"><button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0,offset - 50))}>이전</button><span>{offset + 1}–{offset + fileQuery.data.items.length} / {d.file_count.toLocaleString()}</span><button className="btn" disabled={fileQuery.data.next_offset == null} onClick={() => setOffset(fileQuery.data.next_offset!)}>다음</button></div>
          </>}
        </div>}
        {tab === 'storage' && <div className="dataset-storage"><section><h3>데이터 구성</h3><dl><dt>원본 버전</dt><dd>{d.source_version}</dd><dt>라벨 유형</dt><dd>{d.label_types.map(labelName).join(' · ')}</dd><dt>라벨 수</dt><dd>{d.annotation_count.toLocaleString()}</dd><dt>시퀀스·씬</dt><dd>{d.sequence_count == null ? '독립 이미지' : `${d.sequence_count}개`}</dd><dt>원본</dt><dd><a href={d.source_url} target="_blank" rel="noreferrer">데이터 출처 보기 ↗</a></dd><dt>이용 조건</dt><dd><a href={d.license_url} target="_blank" rel="noreferrer">{d.license} ↗</a></dd></dl></section>
          <section><h3>저장 파일</h3>{archives.length ? archives.map((archive,i) => <div className="dataset-archive" key={`${archive.name}-${i}`}><b>{archive.name}</b><span>{formatBytes(archive.size_bytes)}</span>{archive.s3_key && <code>s3://{archive.s3_bucket}/{archive.s3_key}</code>}{archive.sha256 && <small title={archive.sha256}>SHA-256: {archive.sha256}</small>}</div>) : <p className="muted">저장 묶음 정보가 없는 기존 데이터셋입니다.</p>}</section>
          {metrics.map((metric,i) => <section key={i}><h3>최근 적재</h3><p>{metric.rows.toLocaleString()}개 레코드 · {metric.method} 묶음 적재 · 동시 파일 전송 {metric.transfer_workers}개</p></section>)}
        </div>}
      </section>
      {selected && <FramePreview key={selected.id} datasetId={catalogId} frame={selected} onClose={() => setSelected(null)} />}
    </div></main>
  </div>;
}

function FramePreview({datasetId,frame,onClose}: {datasetId: string; frame: CatalogFrame; onClose: () => void}) {
  const query = useQuery(datasetFrameQuery(datasetId,frame.id));
  useEffect(() => { const old = document.activeElement as HTMLElement | null; const dialog = document.getElementById('dataset-frame-dialog') as HTMLDialogElement | null; dialog?.showModal(); return () => { dialog?.close(); old?.focus(); }; }, []);
  return <dialog id="dataset-frame-dialog" className="dataset-dialog" onCancel={onClose}><div className="dataset-dialog-head"><div><h2>프레임 {frame.source_id}</h2><p>{frame.width} × {frame.height} · 원본 카메라</p></div><button className="icon-btn" onClick={onClose} aria-label="프레임 닫기"><Icon name="close" /></button></div>
    {query.data?.segmentation_preview ? <CatalogMaskPreview key={query.data.segmentation_preview.asset_id} frame={frame} preview={query.data.segmentation_preview} />
      : query.data?.annotations.some(a => a.coordinate_frame === 'A2D2_NATIVE') ? <CatalogGtPreview frame={frame} annotations={query.data.annotations} /> : <img className="dataset-preview-image" src={frame.image_url} alt={`프레임 ${frame.source_id} 원본`} />}
    <div className="dataset-preview-details">{query.isPending ? <p role="status">라벨 정보 불러오는 중</p> : query.isError ? <p>라벨 정보를 불러오지 못했어요.</p> : <>
      <h3>함께 적재된 파일</h3><div className="dataset-tags">{query.data.assets.map(asset => <a key={asset.id} href={`/api/data-catalog/assets/${asset.id}`} target="_blank" rel="noreferrer">{asset.kind} · {formatBytes(asset.size_bytes)}</a>)}</div>
      <h3>{query.data.segmentation_preview ? '정답 분할 마스크 1장' : `정답 라벨 ${query.data.annotations.length}개`}</h3><p className="muted small">아래에서 원본 라벨의 좌표·클래스와 속성을 확인할 수 있어요.</p>
      {query.data.annotations.map(a => <details className="dataset-annotation" key={a.source_id}><summary>{a.category ?? labelName(a.kind)} · {a.source_id}</summary><p className="muted small">좌표 기준: {a.coordinate_frame ?? '없음'}</p><pre>{JSON.stringify(a.payload,null,2)}</pre></details>)}
    </>}</div>
  </dialog>;
}

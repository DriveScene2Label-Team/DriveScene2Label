import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { AppMark } from '@/components/AppMark';
import { Icon } from '@/components/Icon';
import { MoreMenu } from '@/components/MoreMenu';
import { datasetCatalogQuery, formatBytes, labelName } from '@/features/cameraCatalog/datasets';
import { PageState } from '@/features/workspace/WorkspaceToolbar';
import { springUploads } from '@/app/deployment';
import { searchUrl } from '@/app/urls';
import { DeleteDataButton, StorageUsage, formatStorageBytes } from '@/features/scenes/StorageManagement';
import { registeredLibraryQuery, sensorLabel } from '@/features/scenes/registeredLibrary';
import '@/styles/datasetCatalog.css';

export default function DatasetCatalogPage() {
  const catalog = useQuery({...datasetCatalogQuery(), enabled: !springUploads});
  const registered = useQuery({...registeredLibraryQuery(), enabled: springUploads});
  const query = springUploads ? registered : catalog;
  const [search, setSearch] = useState('');
  const [sensor, setSensor] = useState('all');
  useEffect(() => { const previous = document.title; document.title = '데이터 목록 - DriveScene2Label'; return () => { document.title = previous; }; }, []);
  const all = catalog.data?.datasets ?? [];
  const term = search.trim().toLowerCase();
  const filtered = all.filter(d => `${d.name} ${d.family}`.toLowerCase().includes(term) && (sensor === 'all' || d.modalities.includes('lidar') === (sensor === 'lidar')));
  const uploads = (registered.data ?? []).filter(d =>
    `${d.name} ${d.version} ${sensorLabel[d.sensorKind]}`.toLowerCase().includes(term) && (sensor === 'all' || sensor === d.sensorKind));
  const count = springUploads ? uploads.length : filtered.length;
  return <div className="app app--lib">
    <header className="toolbar"><div className="tb-left"><AppMark to="/datasets" label="DriveScene2Label 데이터 목록" /></div><div />
      <div className="tb-right"><Link className="btn plain" to="/scenes">씬 탐색</Link><Link className="btn primary" to="/uploads">데이터 업로드</Link><MoreMenu workspace={false} /></div></header>
    <main className="library" id="main"><div className="lib">
      <section className="lib-hero"><div className="lib-eyebrow">데이터 라이브러리</div><h1 className="lib-title">내 데이터셋</h1>
        {springUploads ? <StorageUsage /> : <p className="lib-lead">데이터셋을 선택해 파일과 센서 구성, 프레임과 라벨을 확인하세요.</p>}
        <div className="searchfield" role="search"><Icon name="search" /><label className="sr-only" htmlFor="dataset-search">데이터셋 찾기</label>
          <input id="dataset-search" type="search" placeholder="이름 또는 데이터 종류로 찾기" value={search} onChange={e => setSearch(e.target.value)} />
          {search && <button className="clear" aria-label="검색어 지우기" onClick={() => setSearch('')}><Icon name="close" /></button>}</div>
      </section>
      <div className="lib-bar"><div className="seg" role="group" aria-label="센서 구성 필터">
        {[['all','전체'],['lidar','LiDAR 포함'],['camera','LiDAR 없음'], ...(springUploads && registered.data?.some(d => d.sensorKind === 'unknown') ? [['unknown','센서 미확인']] : [])].map(([id,label]) => <button key={id} aria-pressed={sensor === id} onClick={() => setSensor(id!)}>{label}</button>)}</div>
        <span className="gap" /><span className="muted small">데이터셋 {count}개</span><button className="btn plain" onClick={() => void query.refetch()} disabled={query.isFetching}>새로고침</button></div>
      {query.isPending ? <div className="empty" role="status"><span className="spinner" />데이터 목록 불러오는 중</div> : query.isError ? <PageState title="데이터 목록을 불러오지 못했어요" actions={<button className="btn" onClick={() => void query.refetch()}>다시 시도</button>} /> : <>
        <div className="dataset-grid">{springUploads ? uploads.map(d => <article className="card dataset-card registered-card" key={d.id}>
          <div className="dataset-card-top"><span className="dataset-family">{d.version}</span><span className="muted small">#{d.id}</span></div>
          <h2><Link to={searchUrl(d.id)}>{d.name}</Link></h2>
          <div className="dataset-tags"><span>{sensorLabel[d.sensorKind]}</span><span>{d.hasLabels ? '원본 라벨 있음' : '원본 라벨 없음'}</span></div>
          <dl className="dataset-stats"><div><dt>씬</dt><dd>{d.sceneCount}개</dd></div><div><dt>프레임</dt><dd>{d.frameCount.toLocaleString()}</dd></div><div><dt>업로드 용량</dt><dd>{d.sizeBytes == null ? '미기록' : formatStorageBytes(d.sizeBytes)}</dd></div></dl>
          <div className="dataset-card-bottom">{d.canDelete && <DeleteDataButton datasetId={d.id} name={`${d.name} (#${d.id})`}/>}<Link className="btn weak sm" to={searchUrl(d.id)}>씬 열기 →</Link></div>
        </article>) : filtered.map(d => <article className="card" key={d.id}><Link className="card-hit dataset-card" to={`/datasets/${d.id}`} aria-label={`${d.name} 데이터셋 열기`}>
          <div className="dataset-card-top"><span className="dataset-family">{d.family}</span><span className="dataset-ready"><Icon name="check" />적재 완료</span></div>
          <h2>{d.name}</h2><p className="dataset-description">{d.description}</p>
          <div className="dataset-tags">{d.modalities.map(m => <span key={m}>{m === 'camera' ? '카메라' : m === 'lidar' ? 'LiDAR' : m === 'radar' ? '레이더' : m}</span>)}{d.label_types.filter(t => t !== 'IGNORE_2D').map(t => <span key={t}>{labelName(t)}</span>)}</div>
          <dl className="dataset-stats"><div><dt>프레임</dt><dd>{d.frame_count.toLocaleString()}</dd></div><div><dt>등록 파일</dt><dd>{d.file_count.toLocaleString()}</dd></div><div><dt>저장 묶음 용량</dt><dd>{formatBytes(d.total_bytes)}</dd></div></dl>
          <div className="dataset-card-bottom"><span>{d.source_split}</span><span>데이터 확인 →</span></div>
        </Link></article>)}</div>
        {count === 0 && <div className="empty"><Icon name="search" /><b>표시할 데이터셋이 없어요</b>{term || sensor !== 'all' ? <button className="btn" onClick={() => { setSearch(''); setSensor('all'); }}>전체 데이터 보기</button> : <Link className="btn" to="/uploads">데이터 업로드</Link>}</div>}
      </>}
      {!springUploads && <p className="lib-note">센서 구성은 실제 적재된 파일을 기준으로 표시합니다. 라벨 유형과 좌표계는 데이터셋별로 보존됩니다.</p>}
    </div></main>
  </div>;
}

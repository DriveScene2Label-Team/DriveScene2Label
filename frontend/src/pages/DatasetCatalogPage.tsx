import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { springUploads } from '@/app/deployment';
import { searchUrl } from '@/app/urls';
import { AppMark } from '@/components/AppMark';
import { Icon } from '@/components/Icon';
import { MoreMenu } from '@/components/MoreMenu';
import { datasetCatalogQuery } from '@/features/cameraCatalog/datasets';
import { localCard, matchesCard, registeredCard, type CatalogCard } from '@/features/scenes/catalogCards';
import { DatasetCardPreview } from '@/features/scenes/DatasetCardPreview';
import { registeredLibraryQuery, sensorLabel, type SensorKind } from '@/features/scenes/registeredLibrary';
import { DeleteDataButton, StorageUsage, formatStorageBytes, useRemovingDatasets } from '@/features/scenes/StorageManagement';
import { PageState } from '@/features/workspace/WorkspaceToolbar';
import '@/styles/datasetCatalog.css';

const number = new Intl.NumberFormat('ko-KR');
const filters = ['all', 'lidar', 'camera', 'unknown'] as const;
type Filter = SensorKind | 'all';

function DatasetCard({card, totalBytes}: {card: CatalogCard; totalBytes: number}) {
  const share = card.bytes !== null && totalBytes > 0 ? card.bytes / totalBytes * 100 : null;
  const shareLabel = share === null ? '' : share > 0 && share < 0.1 ? '0.1% 미만' : share.toLocaleString('ko-KR', {maximumFractionDigits: 1}) + '%';
  return <article className="library-card">
    <DatasetCardPreview card={card} />
    <div className="library-card-body">
      <h2><Link className="catalog-card-link" to={card.href}>{card.title}</Link></h2>
      <p className="catalog-description">{card.description}</p>
      <div className="catalog-tags">
        <span className={'catalog-sensor sensor-' + card.sensor}>{sensorLabel[card.sensor]}</span>
        {card.tags.filter(tag => tag !== 'LiDAR').map(tag => <span key={tag}>{tag}</span>)}
      </div>
      <dl className="catalog-card-stats">
        <div><dt>프레임</dt><dd>{number.format(card.frames)}</dd></div>
        <div><dt>등록 파일</dt><dd>{number.format(card.files)}</dd></div>
        <div><dt>저장 용량</dt><dd>{card.bytes === null ? '미기록' : formatStorageBytes(card.bytes)}</dd></div>
      </dl>
      {share !== null && <div className="catalog-share"><progress aria-label="저장 용량 비중" max={100} value={share} />
        <small>목록에 기록된 용량의 {shareLabel}</small></div>}
      <footer className="library-card-footer"><span className="catalog-source">{card.source}</span>
        {card.deletion && <DeleteDataButton {...card.deletion} />}
        <Link className="catalog-open" to={card.href} aria-label={card.title + ' 데이터 확인'}>데이터 확인 <span aria-hidden="true">→</span></Link>
      </footer>
    </div>
  </article>;
}

export default function DatasetCatalogPage({returnTo}: {returnTo?: string}) {
  const catalog = useQuery({...datasetCatalogQuery(), enabled: !springUploads});
  const registered = useQuery({...registeredLibraryQuery(), enabled: springUploads});
  const query = springUploads ? registered : catalog;
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<Filter>('all');
  useEffect(() => {
    const previous = document.title;
    document.title = '데이터셋 - DriveScene2Label';
    return () => { document.title = previous; };
  }, []);
  const removing = useRemovingDatasets();
  const cards = springUploads ? (registered.data ?? []).filter(d=>!removing.includes(d.id)).map(registeredCard) : (catalog.data?.datasets ?? []).map(localCard);
  const term = search.trim().toLocaleLowerCase('ko-KR');
  const visible = cards.filter(card => (filter === 'all' || card.sensor === filter) && matchesCard(card, term));
  const counts = {all: cards.length, lidar: 0, camera: 0, unknown: 0};
  let frames = 0, files = 0, totalBytes = 0;
  for (const card of cards) {
    counts[card.sensor]++;
    frames += card.frames;
    files += card.files;
    totalBytes += card.bytes ?? 0;
  }
  const firstScene = registered.data?.find(d => d.sceneCount > 0);
  const scenesLink = returnTo ?? (springUploads ? firstScene && searchUrl(firstScene.id) : '/scenes');
  return <div className="app app--lib catalog-page">
    <header className="catalog-header">
      <div className="catalog-header-inner"><AppMark to="/datasets" label="DriveScene2Label 데이터 목록" />
        <nav aria-label="주 메뉴"><Link aria-current="page" to="/datasets">데이터셋</Link>
          {scenesLink && <Link to={scenesLink}>씬 탐색</Link>}</nav>
        <div className="catalog-actions"><Link className="btn primary" to="/uploads">데이터 업로드</Link><MoreMenu workspace={false} /></div>
      </div>
    </header>
    <main className="library" id="main"><div className="catalog-content">
      <div className="catalog-heading"><h1>데이터셋</h1>{springUploads && <StorageUsage />}</div>
      {query.data && <dl className="catalog-totals" aria-label="전체 데이터 통계">
        <div><dt>데이터셋</dt><dd>{number.format(cards.length)}<small>개</small></dd></div>
        <div><dt>총 프레임</dt><dd>{number.format(frames)}<small>장</small></dd></div>
        <div><dt>등록 파일</dt><dd>{number.format(files)}<small>개</small></dd></div>
        <div><dt>기록된 저장 용량</dt><dd>{formatStorageBytes(totalBytes)}</dd></div>
      </dl>}
      <div className="catalog-tools">
        <label className="catalog-search"><Icon name="search" /><span className="sr-only">데이터셋 찾기</span>
          <input type="search" placeholder="이름 또는 데이터 종류로 찾기" value={search} onChange={e => setSearch(e.target.value)} /></label>
        <div className="catalog-filters" role="group" aria-label="센서 구성 필터">
          {filters.filter(f => f !== 'unknown' || counts.unknown > 0 || filter === 'unknown').map(f =>
            <button type="button" key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}>
              {f === 'all' ? '전체' : sensorLabel[f]} <small aria-hidden="true">{counts[f]}</small>
            </button>)}
        </div>
        <button className="btn catalog-refresh" aria-label="새로고침" onClick={() => void query.refetch()} disabled={query.isFetching}><Icon name="reset" /><span>새로고침</span></button>
      </div>
      {query.isPending ? <div className="empty" role="status"><span className="spinner" />데이터 목록 불러오는 중</div> :
        query.isError ? <PageState title="데이터 목록을 불러오지 못했어요" actions={<button className="btn" onClick={() => void query.refetch()}>다시 시도</button>} /> :
        visible.length ? <div className="dataset-grid">{visible.map(card => <DatasetCard key={card.key} card={card} totalBytes={totalBytes} />)}</div> :
        <div className="empty"><Icon name="search" /><b>표시할 데이터셋이 없어요</b>{term || filter !== 'all'
          ? <button className="btn" onClick={() => { setFilter('all'); setSearch(''); }}>전체 데이터 보기</button>
          : <Link className="btn" to="/uploads">데이터 업로드</Link>}</div>}
    </div></main>
  </div>;
}

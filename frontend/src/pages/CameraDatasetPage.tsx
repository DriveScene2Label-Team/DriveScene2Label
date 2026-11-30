import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { AppMark } from '@/components/AppMark';
import { Icon } from '@/components/Icon';
import { MoreMenu } from '@/components/MoreMenu';
import { cameraCatalogQuery, cameraImageUrl } from '@/features/cameraCatalog/api';
import { PageState } from '@/features/workspace/WorkspaceToolbar';

export default function CameraDatasetPage() {
  const catalog = useQuery(cameraCatalogQuery());
  const [filter, setFilter] = useState('');
  useEffect(() => {
    const previous = document.title;
    document.title = 'KITTI 프레임 목록 - DriveScene2Label';
    return () => { document.title = previous; };
  }, []);
  if (catalog.isPending) return <PageState loading />;
  if (catalog.isError) return <PageState title="카메라 데이터를 불러오지 못했어요" detail="연결을 확인하고 다시 시도해 주세요."
    actions={<button className="btn" onClick={() => void catalog.refetch()}>다시 불러오기</button>} />;
  const frames = catalog.data.frames.filter((frame) => frame.source_frame_id.includes(filter.trim()));
  return <div className="app app--lib">
    <header className="toolbar">
      <div className="tb-left"><AppMark to="/datasets" label="DriveScene2Label 데이터 목록" /></div><div />
      <div className="tb-right"><Link className="btn plain" to="/datasets">데이터 목록</Link><MoreMenu workspace={false} /></div>
    </header>
    <main className="library" id="main"><div className="lib">
      <section className="lib-hero">
        <div className="lib-eyebrow"><span>KITTI Object · Training</span><span>카메라 {catalog.data.frames.length}장</span></div>
        <h1 className="lib-title">어떤 프레임을 확인할까요?</h1>
        <p className="lib-lead">카메라 이미지와 정답 3D 박스를 함께 확인하세요.</p>
        <div className="searchfield" role="search"><Icon name="search" />
          <label className="sr-only" htmlFor="camera-frame-search">프레임 번호로 찾기</label>
          <input id="camera-frame-search" type="search" value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="프레임 번호로 찾기 · 예: 000049" />
          {filter && <button type="button" className="clear" onClick={() => setFilter('')} aria-label="검색어 지우기"><Icon name="close" /></button>}
        </div>
      </section>
      <section aria-label="카메라 프레임 목록">
        <div className="lib-bar"><h2>모든 프레임<span className="count">{frames.length}</span></h2><span className="gap" /><span className="muted small">정답 박스 {catalog.data.counts.BOX_3D}개</span></div>
        <div className="grid">{frames.map((frame) => <article className="card" key={frame.id}>
          <Link className="card-hit" to={`/camera-datasets/kitti?frame=${frame.source_frame_id}`} aria-label={`프레임 ${frame.source_frame_id} 열기`}>
            <span className="card-thumb"><img src={cameraImageUrl(frame.source_frame_id)} alt="" loading="lazy" draggable={false} /></span>
            <span className="card-body"><span className="card-title"><span className="card-name">프레임 {frame.source_frame_id}</span></span>
              <span className="card-desc">KITTI · 왼쪽 컬러 카메라</span><span className="card-meta">{frame.image_width} × {frame.image_height} · 정답 라벨</span></span>
          </Link>
        </article>)}</div>
        {frames.length === 0 && <div className="empty"><Icon name="search" /><b>해당하는 프레임이 없어요</b><button className="btn" onClick={() => setFilter('')}>모든 프레임 보기</button></div>}
      </section>
      <p className="lib-note">각 이미지는 독립된 프레임이에요. 번호 순서가 하나의 주행 영상이나 촬영 시간 순서를 의미하지는 않아요.</p>
    </div></main>
  </div>;
}

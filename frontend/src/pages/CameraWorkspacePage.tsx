import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { Icon } from '@/components/Icon';
import { cameraCatalogQuery, cameraFrameQuery, type CameraAnnotation, type CameraFrame } from '@/features/cameraCatalog/api';
import { CameraView, BevView, type ViewOptions } from '@/features/cameraCatalog/CameraViews';
import { Split } from '@/features/layout/Split';
import { PageState, WorkspaceToolbar, type WorkspaceMode } from '@/features/workspace/WorkspaceToolbar';
import { useLayout } from '@/stores/layout';
import '@/styles/cameraCatalog.css';

const MODES: Array<[WorkspaceMode, string]> = [['cams', '카메라'], ['camlidar', '카메라 + BEV']];
const TABS = [['objects', '객체'], ['jobs', '자동 라벨링'], ['data', '데이터 정보']] as const;
type Tab = typeof TABS[number][0];

export default function CameraWorkspacePage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const catalog = useQuery(cameraCatalogQuery());
  const sourceId = params.get('frame') ?? catalog.data?.frames[0]?.source_frame_id ?? '000000';
  const index = catalog.data?.frames.findIndex((frame) => frame.source_frame_id === sourceId) ?? -1;
  const query = useQuery({ ...cameraFrameQuery(sourceId), enabled: index >= 0 });
  const mode: WorkspaceMode = params.get('view') === 'bev' ? 'camlidar' : 'cams';
  const inspectorHidden = useLayout((s) => s.inspectorHidden);
  const orient = useLayout((s) => s.orient);
  const [ratio, setRatio] = useState(0.6);
  const [tab, setTab] = useState<Tab>('objects');
  const [selected, setSelected] = useState<number | null>(null);
  const [hidden, setHidden] = useState<Set<number>>(() => new Set());
  const [showGt, setShowGt] = useState(true);
  const [showNames, setShowNames] = useState(true);
  const [show2d, setShow2d] = useState(false);
  const [showIgnore, setShowIgnore] = useState(false);
  const [filter, setFilter] = useState('all');
  const frames = catalog.data?.frames;
  const go = (next: number) => {
    const target = frames?.[next];
    if (!target) return;
    setSelected(null); setFilter('all');
    setParams((previous) => { previous.set('frame', target.source_frame_id); return previous; }, { replace: true });
  };
  useEffect(() => {
    const previous = document.title;
    document.title = `KITTI ${sourceId} - DriveScene2Label`;
    return () => { document.title = previous; };
  }, [sourceId]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement;
      if (target.closest('input,select,textarea,[role="tablist"],[role="separator"]') || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        const next = index + (event.key === 'ArrowRight' ? 1 : -1), frame = frames?.[next];
        if (frame) { event.preventDefault(); setSelected(null); setFilter('all'); setParams((previous) => { previous.set('frame', frame.source_frame_id); return previous; }, { replace: true }); }
      } else if (event.key.toLowerCase() === 'g') setShowGt((value) => !value);
      else if (event.key === 'Escape') setSelected(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [frames, index, setParams]);
  if (catalog.isPending) return <PageState loading />;
  if (catalog.isError) return <PageState title="KITTI 데이터를 불러오지 못했어요" actions={<button className="btn" onClick={() => void catalog.refetch()}>다시 불러오기</button>} />;
  if (index < 0) return <PageState title="이 프레임을 찾을 수 없어요" actions={<Link className="btn" to="/camera-datasets">프레임 목록으로</Link>} />;
  const frame = query.data;
  const boxes = frame?.annotations.filter((box) => box.annotation_kind === 'BOX_3D') ?? [];
  const chosen = boxes.find((box) => box.id === selected);
  const toggleHidden = (id: number) => setHidden((previous) => { const next = new Set(previous); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const view: ViewOptions | null = frame ? { frame, selected, hidden, showGt, showNames, show2d, showIgnore, onSelect: setSelected } : null;
  const camera = view ? <CameraView {...view} /> : null;
  return <div className={`app app--ws kitti-workspace${inspectorHidden ? ' insp-hidden' : ''}`}>
    <WorkspaceToolbar title={`KITTI · ${sourceId}`} sub={`왼쪽 컬러 카메라 · ${index + 1} / ${catalog.data.frames.length} 프레임`}
      mode={mode} modes={MODES} onMode={(value) => setParams((previous) => { if (value === 'camlidar') previous.set('view', 'bev'); else previous.delete('view'); return previous; }, { replace: true })}
      backLabel="프레임 목록으로" onBack={() => navigate('/camera-datasets/kitti/frames')} datasetId={null} workspaceMenu={false}
      originBadge={<span className="origin-badge origin-badge--nuscenes"><Icon name="check" />KITTI 원본</span>} />
    <div className="body" id="main">
      <section className="stage" aria-label="카메라 작업 화면">
        <div className="hud" role="toolbar" aria-label="표시">
          <div className="hud-group">
            <button className="hud-tog" aria-pressed={showGt} onClick={() => setShowGt(!showGt)}><Icon name={showGt ? 'eye' : 'eye-off'} /><span className="sw sw-gt" />GT<kbd>G</kbd></button>
            <button className="hud-tog" aria-pressed={showNames} onClick={() => setShowNames(!showNames)}><Icon name="text" />클래스 이름</button>
          </div><span className="hud-gap" />
          <button className="hud-tog" aria-pressed={show2d} onClick={() => setShow2d(!show2d)}>2D 박스</button>
          <button className="hud-tog" aria-pressed={showIgnore} onClick={() => setShowIgnore(!showIgnore)}>제외 영역</button>
        </div>
        <div className="viewport">
          {query.isError ? <div className="empty"><Icon name="warn" /><b>프레임을 불러오지 못했어요</b><button className="hud-btn" onClick={() => void query.refetch()}>다시 불러오기</button></div>
            : !view ? <div className="kitti-image-state" role="status"><span className="spinner" />프레임 불러오는 중</div>
              : mode === 'cams' ? camera : <Split orient={orient} ratio={ratio} max={0.8} onChange={setRatio} onReset={() => setRatio(0.6)} label="카메라와 BEV 영역 비율" a={camera} b={<BevView {...view} />} />}
        </div>
        <div className="tl-bar"><div className="tl">
          <div className="tl-btns"><button className="tl-btn" disabled={index <= 0} onClick={() => go(index - 1)} aria-label="이전 프레임"><Icon name="prev" /></button>
            <button className="tl-btn" disabled={index >= catalog.data.frames.length - 1} onClick={() => go(index + 1)} aria-label="다음 프레임"><Icon name="next" /></button></div>
          <div className="tl-track"><input className="tl-range" type="range" min={0} max={catalog.data.frames.length - 1} value={index}
            style={{ ['--pct' as string]: `${index / Math.max(1, catalog.data.frames.length - 1) * 100}%` }} onChange={(event) => go(Number(event.target.value))}
            aria-label="프레임" aria-valuetext={`${catalog.data.frames.length}프레임 중 ${index + 1}번째`} /></div>
          <div className="tl-read"><span className="tl-frame"><b className="tl-cur">{index + 1}</b><span className="tl-tot"> / {catalog.data.frames.length}</span></span>
            <span className="tl-ts">{query.isPending ? '불러오는 중' : sourceId}</span></div>
          <select className="popup popup--media popup--sm" value={index} onChange={(event) => go(Number(event.target.value))} aria-label="프레임 선택">
            {catalog.data.frames.map((item, i) => <option key={item.id} value={i}>{item.source_frame_id}</option>)}</select>
        </div></div>
      </section>
      <aside className="inspector" hidden={inspectorHidden} aria-label="인스펙터">
        <div className="seg seg--full insp-tabs" role="tablist" aria-label="인스펙터 탭"
          onKeyDown={(event) => { if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return; event.preventDefault(); const at = TABS.findIndex(([key]) => key === tab); const next = TABS[(at + (event.key === 'ArrowRight' ? 1 : 2)) % 3]![0]; setTab(next); document.getElementById(`camera-tab-${next}`)?.focus(); }}>
          {TABS.map(([key, label]) => <button key={key} role="tab" id={`camera-tab-${key}`} aria-selected={tab === key} aria-controls="camera-side-panel" tabIndex={tab === key ? 0 : -1} onClick={() => setTab(key)}>{label}{key === 'objects' && <span className="cnt">{boxes.length}</span>}</button>)}
        </div>
        <div className="insp-panel" id="camera-side-panel" role="tabpanel" aria-labelledby={`camera-tab-${tab}`}>
          {tab === 'objects' && <>
            <ObjectDetail box={chosen} onClose={() => setSelected(null)} />
            <div className="list-tools"><div className="seg seg--sm"><button aria-pressed="true">GT <span className="cnt">{boxes.length}</span></button></div>
              <select className="popup popup--sm" aria-label="클래스로 거르기" value={filter} onChange={(event) => setFilter(event.target.value)}><option value="all">모든 클래스</option>{[...new Set(boxes.map((box) => box.category))].sort().map((category) => <option key={category}>{category}</option>)}</select></div>
            <div className="obj-scroll">{!showGt ? <p className="panel-msg">GT를 숨긴 상태예요. 표시 버튼으로 다시 볼 수 있어요.</p> : <table className="otable" aria-label="현재 프레임의 객체">
              <colgroup><col style={{ width: 48 }} /><col /><col style={{ width: 72 }} /><col style={{ width: 42 }} /></colgroup>
              <thead><tr><th>구분</th><th>클래스와 카메라</th><th>거리</th><th>표시</th></tr></thead>
              <tbody>{boxes.filter((box) => filter === 'all' || box.category === filter).map((box) => <tr key={box.id} tabIndex={0} className={`${selected === box.id ? 'is-sel' : ''} ${hidden.has(box.id) ? 'is-hidden' : ''}`}
                onClick={() => setSelected(box.id)} onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelected(box.id); } }} aria-label={`${box.category} 객체 ${box.source_line}`}>
                <td className="c-lead"><span className="o-ic"><span className="sw sw-gt" /></span></td><td className="c-main"><span className="c-cls">{box.category}</span><span className="c-sub">GT · 왼쪽 카메라</span></td>
                <td className="num">{box.geometric_center_xyz ? Math.hypot(...box.geometric_center_xyz).toFixed(1) : '—'} m</td>
                <td className="c-eye"><button className="eye" aria-pressed={!hidden.has(box.id)} aria-label={`${box.category} 객체 ${box.source_line} ${hidden.has(box.id) ? '보이기' : '숨기기'}`} onClick={(event) => { event.stopPropagation(); toggleHidden(box.id); }}><Icon name={hidden.has(box.id) ? 'eye-off' : 'eye'} /></button></td>
              </tr>)}</tbody></table>}</div>
          </>}
          {tab === 'jobs' && <div className="group"><h2 className="group-title">카메라 전용 자동 라벨링</h2><div className="notice"><Icon name="info" /><span>지금 보이는 박스는 KITTI의 정답 라벨이에요. 카메라 전용 모델은 아직 연결되지 않았어요.</span></div><p className="kitti-panel-copy">모델을 연결하면 이곳에서 라벨을 생성하고 정답과 비교할 수 있어요.</p></div>}
          {tab === 'data' && <DataInfo frame={frame} total={catalog.data.frames.length} boxes={catalog.data.counts.BOX_3D} />}
        </div>
      </aside>
    </div>
  </div>;
}

function ObjectDetail({ box, onClose }: { box?: CameraAnnotation; onClose: () => void }) {
  if (!box) return <section className="editor editor--empty" aria-label="선택한 객체"><span className="empty-ic"><Icon name="cube" /></span><p>화면이나 목록에서 객체를 고르면 위치와 크기를 확인할 수 있어요.</p></section>;
  return <section className="editor" aria-label="선택한 객체">
    <div className="ed-top"><span className="ed-kicker"><span className="sw sw-gt" />정답 객체</span><button className="icon-btn" aria-label="선택 해제" onClick={onClose}><Icon name="close" /></button></div>
    <h2 className="ed-label">{box.category}</h2><p className="ed-meta">왼쪽 카메라 · 객체 {box.source_line}</p>
    <div className="ed-form"><div className="ed-row"><span className="ed-row-l">중심 위치<span className="ed-row-s">X · Y · Z, 미터</span></span><span className="small">{box.geometric_center_xyz?.map((v) => v.toFixed(2)).join(' · ')}</span></div>
      <div className="ed-row"><span className="ed-row-l">크기<span className="ed-row-s">높이 · 너비 · 길이, 미터</span></span><span className="small">{box.dimensions_hwl?.map((v) => v.toFixed(2)).join(' · ')}</span></div>
      <div className="ed-row"><span className="ed-row-l">회전<span className="ed-row-s">카메라 Y축, 라디안</span></span><span>{box.rotation_y?.toFixed(3)}</span></div></div>
  </section>;
}

function DataInfo({ frame, total, boxes }: { frame?: CameraFrame; total: number; boxes: number }) {
  return <div className="group"><h2 className="group-title">KITTI Object</h2><div className="form">
    {([['데이터','Training · 첫 50장'],['카메라',`${total}장 · 왼쪽 컬러`],['정답 박스',`${boxes}개`],['현재 프레임',frame?.source_frame_id ?? '불러오는 중'],['해상도',frame ? `${frame.image_width} × ${frame.image_height}` : '—']] as const).map(([label, value]) => <div className="form-row" key={label}><span className="row-label">{label}</span><span className="row-value">{value}</span></div>)}
    </div><div className="notice"><Icon name="info" /><span>각 프레임은 독립된 이미지예요. 번호 사이에 주행 시간이나 객체 추적 관계가 있지는 않아요.</span></div>
    <details className="disclosure"><summary>좌표 기준</summary><p className="kitti-panel-copy">X는 오른쪽, Y는 아래쪽, Z는 전방이에요. 중심 위치는 물체의 기하학적 중심이며, 원본 바닥 중심도 별도로 보존돼요.</p></details></div>;
}

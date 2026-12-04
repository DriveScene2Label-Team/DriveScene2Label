import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, Navigate, useLocation, useNavigate, useParams, useSearchParams } from 'react-router';
import { catalogFramesQuery, frameName as fileName, PAGE_SIZE, type NativeScene } from '@/features/scenes/catalogFrames';
import { getJson } from '@/api/http';
import { Icon } from '@/components/Icon';
import { registeredLibraryQuery, sensorLabel } from '@/features/scenes/registeredLibrary';
import { SearchIndexStatus } from '@/features/scenes/SearchIndexStatus';
import { PageState, WorkspaceToolbar } from '@/features/workspace/WorkspaceToolbar';
import { PredictionControls, useCatalogPrediction } from '@/features/labeling/CatalogFramePrediction';
import { useLayout } from '@/stores/layout';
import { GroundPlane, useNativeGroundTruth } from '@/features/labeling/NativeGroundTruth';
import { toReviewBoxes } from '@/features/labeling/reviewModel';
import { BoxContextMenu, PredictionLayer, useStagePick, useVisibleBoxes } from '@/features/labeling/PredictionOverlay';
import { ReviewObjectList } from '@/features/labeling/ReviewObjectList';
import { ReviewSaveButton, useFrameReviewSession } from '@/features/labeling/useFrameReviewSession';
import { entryOf, useFrameReview } from '@/stores/frameReview';
import { World3DPanel } from '@/features/world3d/World3DPanel';
import '@/styles/datasetCatalog.css';

type Tab = '라벨 생성' | '객체' | '프레임';
const tabs: Tab[] = ['라벨 생성', '객체', '프레임'];

export default function CameraFramesPage() {
  const {id} = useParams();
  const navigate = useNavigate();
  const {hash} = useLocation();
  const [params, setParams] = useSearchParams();
  const sceneId = params.get('scene');
  const search = sceneId ? '' : params.get('q') ?? '';
  const [term, setTerm] = useState(search);
  const [tab, setTab] = useState<Tab>('라벨 생성');
  const [showGt, setShowGt] = useState(true);
  const [showPred, setShowPred] = useState(true);
  const [showClass, setShowClass] = useState(true);
  const [playing, setPlaying] = useState(false);
  const inspector = useRef<HTMLElement>(null);
  const hidden = useLayout(s => s.inspectorHidden);
  const setHidden = useLayout(s => s.setInspectorHidden);
  const library = useQuery(registeredLibraryQuery());
  const entry = library.data?.find(d => d.id === Number(id));
  const base = '/api/datasets/' + id + '/camera-frames';
  const scenePath=sceneId ? base+'/scenes/'+encodeURIComponent(sceneId) : null;
  const scene=useQuery({queryKey:['catalog-scene',scenePath],enabled:!!scenePath && !!entry,
    queryFn:({signal})=>getJson<NativeScene>(scenePath!,signal)});
  const frameCount=sceneId ? scene.data?.frames : entry?.frameCount;
  const ordinal = Number(params.get('frame'));
  const requested = Number.isSafeInteger(ordinal) && ordinal > 0 ? ordinal - 1 : 0;
  const position = Math.min(requested, Math.max(0, (frameCount ?? 1) - 1));
  const offset = search ? 0 : Math.floor(position / PAGE_SIZE) * PAGE_SIZE;
  const frames = useQuery({...catalogFramesQuery(id ?? '',offset,search,sceneId), enabled:!!entry && (!sceneId || !!scene.data)});
  const total = search ? (frames.data?.length ?? 0) : (frameCount ?? 0);
  const index = Math.min(position, Math.max(0, total - 1));
  const frame = frames.data?.[index - offset];
  useEffect(() => {
    if (hash !== '#labels' || !frame) return;
    setTab('라벨 생성');
    setHidden(false);
    requestAnimationFrame(() => inspector.current?.querySelector<HTMLButtonElement>('button')?.focus());
  }, [hash, frame?.id, setHidden]);
  const path = frame ? base + '/' + frame.id : null;
  const lidar = entry?.sensorKind === 'lidar';
  const bev = params.get('view') === 'bev' || (lidar && params.get('view') !== 'camera');
  const truth = useNativeGroundTruth(path, !!frame?.hasBoxes, lidar);
  const job = useCatalogPrediction(path,scenePath);
  const result = job.state?.result;
  const boxes = useMemo(() => toReviewBoxes(result?.labels), [result]);
  const session = useFrameReviewSession({path, frameId: frame?.id ?? null, state: job.state, boxes, busy: job.busy, playing});
  const visible = useVisibleBoxes(boxes);
  const stage = useStagePick(showPred ? visible : [], session.editable && showPred);
  const review = useFrameReview();
  const activeCount = boxes.filter(b => !entryOf(review, b.index).deleted).length;
  const planned = showPred ? visible.map(b => ({...b, selected: review.selected.has(b.index), deleted: entryOf(review, b.index).deleted})) : [];
  const nextFrame = frames.data?.[index - offset + 1];
  function togglePredictions() {
    if (showPred) review.clearSelection();
    stage.closeMenu();
    setShowPred(!showPred);
  }
  function go(next: number) {
    session.guard(() => {
      setPlaying(false);
      setParams(current => { const p = new URLSearchParams(current); p.set('frame', String(next + 1)); return p; },{replace:true});
    });
  }
  function find(q: string) {
    session.guard(() => {
      setPlaying(false);
      setParams(q ? {q} : {},{replace:true});
    });
  }
  function showInList() {
    setTab('객체');
    setHidden(false);
  }
  useEffect(() => {setTerm(search);}, [search]);
  useEffect(() => {
    if (!playing || !frame) return;
    const timer = window.setTimeout(() => {
      if (index + 1 >= total) {setPlaying(false); return;}
      setParams(current => {const p = new URLSearchParams(current); p.set('frame', String(index + 2)); return p;},{replace:true});
    }, 650);
    return () => window.clearTimeout(timer);
  }, [playing,frame,index,total,setParams]);
  function openLabelPanel() {
    setTab('라벨 생성');
    setHidden(false);
    if (window.matchMedia('(max-width: 900px)').matches) {
      requestAnimationFrame(() => inspector.current?.scrollIntoView({block:'start'}));
    }
  }
  if (library.isError || frames.isError || scene.isError) return <PageState title="프레임을 불러오지 못했어요" actions={<Link to="/datasets">데이터셋 목록</Link>} />;
  if (library.isSuccess && !library.isFetching && !entry) return <Navigate replace to="/datasets" />;
  if (!entry) return <PageState loading />;
  if (!sceneId && !params.has('frame') && !params.has('q')) return <Navigate replace to={'/scenes?dataset='+entry.id}/>;
  const name = frame ? fileName(frame.imagePath) : '';
  return <div className={'app app--ws native-workspace' + (hidden ? ' insp-hidden' : '')} data-mode="cams">
    <WorkspaceToolbar title={scene.data?.name ?? entry.name} sub={(frameCount ?? 0)+'프레임 · '+sensorLabel[entry.sensorKind]}
      mode={bev?'camlidar':'cams'} modes={[['cams','카메라'],['camlidar','카메라 + 3D']]}
      onMode={mode=>setParams(current=>{const p=new URLSearchParams(current); p.set('view',mode==='camlidar'?'bev':'camera'); return p;},{replace:true})}
      backLabel="씬 목록으로" onBack={() => session.guard(() => navigate('/scenes?'+new URLSearchParams({dataset:String(entry.id),...(search ? {q:search} : {})})))}
      datasetId={entry.id} originBadge={<span className="origin-badge">{sensorLabel[entry.sensorKind]}</span>} workspaceMenu={false}
      actions={session.reviewable ? <ReviewSaveButton dirty={session.dirty} saving={session.saving} editable={session.editable} onSave={() => session.submit()}/> : undefined}/>
    <main className="body" id="main">
      <section className="stage" aria-label="센서 화면">
        <div className="hud">
          {(frame?.hasMask || frame?.hasBoxes) && <button className="hud-tog" aria-pressed={showGt} onClick={()=>setShowGt(!showGt)}>GT</button>}
          <button className="hud-tog" aria-pressed={showPred} onClick={togglePredictions}>예측</button>
          <button className="hud-tog" aria-pressed={showClass} onClick={()=>setShowClass(!showClass)}>클래스 이름</button>
          {session.reviewable && <button className="hud-tog" aria-pressed={review.hideDeleted} title="삭제한 박스 숨기기 (H)"
            onClick={review.toggleHideDeleted}>삭제 숨기기</button>}
          <span className="hud-gap"/><button className="hud-btn" aria-controls="frame-inspector" onClick={openLabelPanel}>라벨 생성</button>
        </div>
        <div className="viewport native-viewport">
          {frame && path ? <figure className="native-image">
            <svg viewBox={'0 0 '+frame.width+' '+frame.height} role="group" aria-label={name+' 카메라 원본과 라벨'}
              className={session.editable ? 'is-reviewing' : undefined} onClick={stage.onClick} onContextMenu={stage.onContextMenu}>
              <image href={path+'/image'} width={frame.width} height={frame.height}/>
              {showGt && frame.hasMask && <image href={path+'/overlay'} width={frame.width} height={frame.height} opacity={0.45}/>}
              {showGt && truth.data?.map((b,i)=>b.box && <g key={i} className="dataset-gt-box">
                <rect x={b.box[0]} y={b.box[1]} width={b.box[2]-b.box[0]} height={b.box[3]-b.box[1]}/>
                {showClass && <text x={b.box[0]} y={Math.max(16,b.box[1]-3)}>{b.name}</text>}
              </g>)}
              {showPred && <PredictionLayer boxes={visible} showClass={showClass} fontSize={Math.max(15,frame.width / 70)} editable={session.editable}/>}
            </svg><figcaption>{name} · {frame.width} × {frame.height}</figcaption>
            {showPred && session.editable && stage.menu && <BoxContextMenu menu={stage.menu} onClose={stage.closeMenu} onShowList={showInList}/>}
          </figure> : <div className="stage-state" role="status">{frames.isPending?'프레임 불러오는 중…':'검색 결과가 없어요'}</div>}
          {bev && frame && path && <World3DPanel path={path} nextPath={nextFrame ? base+'/'+nextFrame.id : null} lidar={lidar}
            truth={showGt ? truth.data ?? [] : []} labels={result?.labels} predictions={planned} imageHeight={result?.height ?? frame.height}
            names={showClass} onPick={session.editable && showPred ? review.select : undefined} onClear={review.clearSelection}
            fallback={<GroundPlane truth={showGt ? truth.data??[] : []} names={showClass} predicted={planned}
              onSelect={session.editable ? review.select : undefined}/>}/>}
        </div>
        {total>1 && <div className="tl-bar"><div className="tl">
          <div className="tl-btns">
            <button className="tl-btn" aria-label="이전 프레임" disabled={index<=0} onClick={()=>go(index-1)}><Icon name="prev"/></button>
            <button className="tl-btn tl-play" aria-label={playing?'일시정지':'재생'} disabled={total<2} onClick={()=>{
              if (playing) { setPlaying(false); return; }
              session.guard(() => { if (index>=total-1) go(0); setPlaying(true); });
            }}><Icon name={playing?'pause':'play'}/></button>
            <button className="tl-btn" aria-label="다음 프레임" disabled={index+1>=total} onClick={()=>go(index+1)}><Icon name="next"/></button>
          </div>
          <input className="native-slider" aria-label="프레임 위치" type="range" min={1} max={Math.max(1,total)}
            value={index+1} disabled={total<2} onChange={e=>go(Number(e.target.value)-1)}/>
          <span className="mono">{total?index+1:0} / {total}</span>
        </div></div>}
      </section>
      <aside ref={inspector} id="frame-inspector" className="inspector" hidden={hidden} aria-label="인스펙터">
        <div className="seg seg--full insp-tabs" role="group" aria-label="인스펙터 탭">
          {tabs.map(t=><button key={t} aria-pressed={t===tab} onClick={()=>setTab(t)}>{t}{t==='객체' && result && <span className="cnt">{activeCount}</span>}</button>)}
        </div>
        <div className="insp-panel">
          {tab==='라벨 생성' && frame && <PredictionControls job={job} name={scene.data?.name ?? name} lidar={lidar} sceneFrames={scene.data?.frames}/>}
          {tab==='객체' && frame && result && job.state && path &&
            <ReviewObjectList boxes={boxes} state={job.state} path={path} editable={session.editable} lockReason={session.lockReason}/>}
          {tab==='객체' && frame && <section className="group"><h3 className="group-title">{result ? '원본 데이터' : '현재 프레임 객체'}</h3>
            {!result && <p>이 프레임에 저장된 예측이 없어요.</p>}
            {frame.hasMask && <a className="link" href={path+'/mask'}>원본 GT 마스크 열기</a>}
            {frame.hasBoxes && <a className="link" href={path+'/boxes'}>원본 GT 박스 열기</a>}
            {entry.version==='inferred-files' ? <Link className="link" to={'/datasets/'+entry.id+'/schema?frame='+frame.id}>이 사진에 연결된 라벨</Link>
              : entry.version!=='camvid-segnet' && <a className="link" href={path+'/calibration'}>{lidar?'카메라 메타데이터':'카메라 보정값'} 열기</a>}
            {lidar && <a className="link" href={path+'/lidar'}>LiDAR 점군 받기</a>}
          </section>}
          {tab==='프레임' && <section className="group"><h3 className="group-title">프레임 탐색</h3>
            <SearchIndexStatus datasetId={entry.id} catalog/>
            {!sceneId && <form className="native-search" onSubmit={e=>{e.preventDefault();find(term.trim());}}>
              <input className="popup" aria-label="이미지 검색어" value={term} onChange={e=>setTerm(e.target.value)} maxLength={1000} placeholder="장면 설명으로 검색"/>
              <button className="btn primary">검색</button>
            </form>}
            {search && <button className="btn plain" onClick={()=>find('')}>전체 프레임</button>}
            <div className="native-thumbs">{frames.data?.map((f,i)=><button key={f.id} aria-pressed={f.id===frame?.id}
              onClick={()=>go(offset+i)}><img loading="lazy" alt="" src={base+'/'+f.id+'/image'}/><span>{fileName(f.imagePath)}</span></button>)}</div>
          </section>}
        </div>
      </aside>
    </main>
    {session.dialog}
  </div>;
}

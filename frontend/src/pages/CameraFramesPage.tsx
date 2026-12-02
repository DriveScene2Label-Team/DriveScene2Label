import { useEffect, useRef, useState } from 'react';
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
import '@/styles/datasetCatalog.css';

type Tab = '라벨 생성' | '객체' | '프레임';
const tabs: Tab[] = ['라벨 생성', '객체', '프레임'];
const cuboidEdges = [[0,1],[2,3],[4,5],[6,7],[0,2],[1,3],[4,6],[5,7],[0,4],[1,5],[2,6],[3,7]] as const;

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
  function go(next: number) {
    setPlaying(false);
    setParams(current => { const p = new URLSearchParams(current); p.set('frame', String(next + 1)); return p; },{replace:true});
  }
  function find(q: string) {
    setPlaying(false);
    setParams(q ? {q} : {},{replace:true});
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
  const name = frame ? fileName(frame.imagePath) : '';
  return <div className={'app app--ws native-workspace' + (hidden ? ' insp-hidden' : '')} data-mode="cams">
    <WorkspaceToolbar title={scene.data?.name ?? entry.name} sub={(frameCount ?? 0)+'프레임 · '+sensorLabel[entry.sensorKind]}
      mode={bev?'camlidar':'cams'} modes={[['cams','카메라'],['camlidar','카메라 + 3D']]}
      onMode={mode=>setParams(current=>{const p=new URLSearchParams(current); p.set('view',mode==='camlidar'?'bev':'camera'); return p;},{replace:true})}
      backLabel="씬 목록으로" onBack={() => navigate('/scenes?'+new URLSearchParams({dataset:String(entry.id),...(search ? {q:search} : {})}))}
      datasetId={entry.id} originBadge={<span className="origin-badge">{sensorLabel[entry.sensorKind]}</span>} workspaceMenu={false}/>
    <main className="body" id="main">
      <section className="stage" aria-label="센서 화면">
        <div className="hud">
          {(frame?.hasMask || frame?.hasBoxes) && <button className="hud-tog" aria-pressed={showGt} onClick={()=>setShowGt(!showGt)}>GT</button>}
          <button className="hud-tog" aria-pressed={showPred} onClick={()=>setShowPred(!showPred)}>예측</button>
          <button className="hud-tog" aria-pressed={showClass} onClick={()=>setShowClass(!showClass)}>클래스 이름</button>
          <span className="hud-gap"/><button className="hud-btn" aria-controls="frame-inspector" onClick={openLabelPanel}>라벨 생성</button>
        </div>
        <div className="viewport native-viewport">
          {frame && path ? <figure className="native-image">
            <svg viewBox={'0 0 '+frame.width+' '+frame.height} role="img" aria-label={name+' 카메라 원본과 라벨'}>
              <image href={path+'/image'} width={frame.width} height={frame.height}/>
              {showGt && frame.hasMask && <image href={path+'/overlay'} width={frame.width} height={frame.height} opacity={0.45}/>}
              {showGt && truth.data?.map((b,i)=>b.box && <g key={i} className="dataset-gt-box">
                <rect x={b.box[0]} y={b.box[1]} width={b.box[2]-b.box[0]} height={b.box[3]-b.box[1]}/>
                {showClass && <text x={b.box[0]} y={Math.max(16,b.box[1]-3)}>{b.name}</text>}
              </g>)}
              {showPred && result?.labels.map((label,i) => <g key={i}>
                {label.projectedCorners?.length===8 ?
                  <path d={cuboidEdges.map(([a,b])=>'M'+label.projectedCorners![a]!.join(',')+'L'+label.projectedCorners![b]!.join(',')).join(' ')}
                    fill="none" stroke="#49a2ff" strokeWidth="2" vectorEffect="non-scaling-stroke"/> :
                  <rect x={label.box[0]} y={label.box[1]} width={label.box[2]-label.box[0]} height={label.box[3]-label.box[1]}
                    fill="none" stroke="#49a2ff" strokeWidth="2" strokeDasharray="5 3" vectorEffect="non-scaling-stroke" />}
                {showClass && <text x={label.box[0]+2} y={Math.max(16,label.box[1]-3)} fill="white" stroke="#101a2c" strokeWidth={3}
                  paintOrder="stroke" fontSize={Math.max(15,frame.width / 70)}>{label.name}</text>}
              </g>)}
            </svg><figcaption>{name} · {frame.width} × {frame.height}</figcaption>
          </figure> : <div className="stage-state" role="status">{frames.isPending?'프레임 불러오는 중…':'검색 결과가 없어요'}</div>}
          {bev && frame && <GroundPlane truth={showGt ? truth.data??[] : []} predicted={showPred ? result?.labels??[] : []} names={showClass}/>}
        </div>
        <div className="tl-bar"><div className="tl">
          <div className="tl-btns">
            <button className="tl-btn" aria-label="이전 프레임" disabled={index<=0} onClick={()=>go(index-1)}><Icon name="prev"/></button>
            <button className="tl-btn tl-play" aria-label={playing?'일시정지':'재생'} disabled={total<2} onClick={()=>{if(!playing && index>=total-1)go(0);setPlaying(!playing);}}><Icon name={playing?'pause':'play'}/></button>
            <button className="tl-btn" aria-label="다음 프레임" disabled={index+1>=total} onClick={()=>go(index+1)}><Icon name="next"/></button>
          </div>
          <input className="native-slider" aria-label="프레임 위치" type="range" min={1} max={Math.max(1,total)}
            value={index+1} disabled={total<2} onChange={e=>go(Number(e.target.value)-1)}/>
          <span className="mono">{total?index+1:0} / {total}</span>
        </div></div>
      </section>
      <aside ref={inspector} id="frame-inspector" className="inspector" hidden={hidden} aria-label="인스펙터">
        <div className="seg seg--full insp-tabs" role="group" aria-label="인스펙터 탭">
          {tabs.map(t=><button key={t} aria-pressed={t===tab} onClick={()=>setTab(t)}>{t}{t==='객체' && result && <span className="cnt">{result.labels.length}</span>}</button>)}
        </div>
        <div className="insp-panel">
          {tab==='라벨 생성' && frame && <PredictionControls job={job} name={scene.data?.name ?? name} lidar={lidar} sceneFrames={scene.data?.frames}/>}
          {tab==='객체' && frame && <section className="group"><h3 className="group-title">현재 프레임 객체</h3>
            {result ? <><p>화면에 표시한 예측 {result.labels.length}개</p><ul>{result.labels.map((l,i)=><li key={i}>{l.name}
              {l.projectedCorners ? ' · 3D 예측' : ' · 기존 카메라 투영'} · {(l.score*100).toFixed(0)}점</li>)}</ul></>
              : <p>이 프레임에 저장된 예측이 없어요.</p>}
            {frame.hasMask && <a className="link" href={path+'/mask'}>원본 GT 마스크 열기</a>}
            {frame.hasBoxes && <a className="link" href={path+'/boxes'}>원본 GT 박스 열기</a>}
            {entry.version!=='camvid-segnet' && <a className="link" href={path+'/calibration'}>{lidar?'카메라 메타데이터':'카메라 보정값'} 열기</a>}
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
  </div>;
}

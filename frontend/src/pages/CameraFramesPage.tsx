import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, Navigate, useParams } from 'react-router';
import { getJson } from '@/api/http';
import { registeredLibraryQuery } from '@/features/scenes/registeredLibrary';
import { SearchIndexStatus } from '@/features/scenes/SearchIndexStatus';
import { PageState } from '@/features/workspace/WorkspaceToolbar';
import { CatalogFramePrediction } from '@/features/labeling/CatalogFramePrediction';
import '@/styles/datasetCatalog.css';

interface Frame { id: number; imagePath: string; split: string; width: number; height: number; hasMask: boolean; hasBoxes:boolean }

export default function CameraFramesPage() {
  const { id } = useParams();
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<number | null>(null);
  const [opacity, setOpacity] = useState(50);
  const [term,setTerm]=useState('');
  const [search,setSearch]=useState('');
  const library = useQuery(registeredLibraryQuery());
  const entry = library.data?.find(d => d.id === Number(id));
  const base = '/api/datasets/' + id + '/camera-frames';
  const frames = useQuery({queryKey:['camera-frames',id,offset,search], enabled:!!entry,
    queryFn:({signal}) => getJson<Frame[]>(search ? base+'/search?q='+encodeURIComponent(search) : base+'?offset='+offset,signal)});
  if (library.isError || frames.isError) return <PageState title="프레임을 불러오지 못했어요" actions={<Link to="/datasets">데이터셋 목록</Link>} />;
  if (library.isSuccess && !library.isFetching && !entry) return <Navigate replace to="/datasets" />;
  if (!entry || !frames.data) return <PageState loading />;
  const current = frames.data.find(f => f.id === selected);
  function page(next: number) { setSelected(null); setOffset(next); }
  return <main className="camera-frames">
    <Link to="/datasets">← 데이터셋 목록</Link><h1>{entry.name}</h1>
    <p>{entry.frameCount}프레임 · {entry.sensorKind==='lidar'?'카메라 + LiDAR':'카메라'} · {entry.version==='camvid-segnet' ? 'GT 분할 마스크' : entry.hasLabels ? 'GT 박스' : '원본 라벨 없음'}</p>
    <SearchIndexStatus datasetId={entry.id} catalog />
    <form onSubmit={e=>{e.preventDefault();page(0);setSearch(term.trim());}}>
      <input aria-label="이미지 검색어" placeholder="예: street with buildings" maxLength={1000} value={term} onChange={e=>setTerm(e.target.value)} />
      <button className="btn" type="submit">이미지 검색</button>
      {search && <button className="btn" type="button" onClick={()=>{setTerm('');setSearch('');page(0);}}>전체 프레임</button>}
    </form>
    {search && frames.data.length===0 && <p>검색할 이미지가 없습니다. 위에서 인덱싱 상태를 확인해 주세요.</p>}
    {current && <section aria-label="선택한 프레임"><h2>{current.imagePath.split('/').pop()}</h2>
      <div className="camera-frame-preview"><img src={base+'/'+current.id+'/image'} alt="카메라 원본" />
        {current.hasMask && <img src={base+'/'+current.id+'/overlay'} alt="정답 분할 마스크" style={{opacity:opacity/100}} />}</div>
      {current.hasMask && <label>마스크 불투명도 <input type="range" min={0} max={100} value={opacity} onChange={e=>setOpacity(Number(e.target.value))} /> {opacity}% · </label>}
      <a href={base+'/'+current.id+(current.hasMask?'/mask':'/calibration')} target="_blank" rel="noreferrer">{current.hasMask?'원본 마스크':entry.sensorKind==='lidar'?'카메라 메타데이터':'보정값'} 열기</a>
      {entry.sensorKind==='lidar' && <> · <a href={base+'/'+current.id+'/lidar'}>LiDAR NPZ 받기</a></>}
      {current.hasBoxes && <> · <a href={base+'/'+current.id+'/boxes'} target="_blank" rel="noreferrer">GT 박스 원본 열기</a></>}
      <button className="btn" onClick={()=>setSelected(null)}>닫기</button>
      <CatalogFramePrediction key={current.id} base={base} frame={current.id} lidar={entry.sensorKind==='lidar'} /></section>}
    <div className="camera-frame-grid">{frames.data.map(frame=><button className="card" key={frame.id} onClick={()=>setSelected(frame.id)}>
      <img loading="lazy" src={base+'/'+frame.id+'/image'} alt="" /><strong>{frame.imagePath.split('/').pop()}</strong>
      <span>{frame.split} · {frame.width} × {frame.height}</span></button>)}</div>
    {!search && entry.frameCount > 50 && <nav aria-label="프레임 페이지">
      <button className="btn" disabled={!offset} onClick={()=>page(offset-50)}>이전</button>
      <button className="btn" disabled={offset+50>=entry.frameCount} onClick={()=>page(offset+50)}>다음</button></nav>}
  </main>;
}

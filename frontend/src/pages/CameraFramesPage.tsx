import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, Navigate, useParams } from 'react-router';
import { getJson } from '@/api/http';
import { registeredLibraryQuery } from '@/features/scenes/registeredLibrary';
import { PageState } from '@/features/workspace/WorkspaceToolbar';
import '@/styles/datasetCatalog.css';

interface Frame { id: number; imagePath: string; split: string; width: number; height: number; hasMask: boolean; hasBoxes:boolean }

export default function CameraFramesPage() {
  const { id } = useParams();
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<number | null>(null);
  const [opacity, setOpacity] = useState(50);
  const library = useQuery(registeredLibraryQuery());
  const entry = library.data?.find(d => d.id === Number(id));
  const base = '/api/datasets/' + id + '/camera-frames';
  const frames = useQuery({queryKey:['camera-frames',id,offset], enabled:!!entry,
    queryFn:({signal}) => getJson<Frame[]>(base + '?offset=' + offset,signal)});
  if (library.isError || frames.isError) return <PageState title="프레임을 불러오지 못했어요" actions={<Link to="/datasets">데이터셋 목록</Link>} />;
  if (library.isSuccess && !entry) return <Navigate replace to="/datasets" />;
  if (!entry || !frames.data) return <PageState loading />;
  const current = frames.data.find(f => f.id === selected);
  function page(next: number) { setSelected(null); setOffset(next); }
  return <main className="camera-frames">
    <Link to="/datasets">← 데이터셋 목록</Link><h1>{entry.name}</h1>
    <p>{entry.frameCount}프레임 · {entry.version==='camvid-segnet' ? 'GT 분할 마스크' : entry.hasLabels ? '카메라 보정값 · GT 박스' : '카메라 보정값 · 원본 라벨 없음'}</p>
    {current && <section aria-label="선택한 프레임"><h2>{current.imagePath.split('/').pop()}</h2>
      <div className="camera-frame-preview"><img src={base+'/'+current.id+'/image'} alt="카메라 원본" />
        {current.hasMask && <img src={base+'/'+current.id+'/overlay'} alt="정답 분할 마스크" style={{opacity:opacity/100}} />}</div>
      {current.hasMask && <label>마스크 불투명도 <input type="range" min={0} max={100} value={opacity} onChange={e=>setOpacity(Number(e.target.value))} /> {opacity}% · </label>}
      <a href={base+'/'+current.id+(current.hasMask?'/mask':'/calibration')} target="_blank" rel="noreferrer">{current.hasMask?'원본 마스크':'보정값'} 열기</a>
      {current.hasBoxes && <> · <a href={base+'/'+current.id+'/boxes'} target="_blank" rel="noreferrer">GT 박스 원본 열기</a></>}
      <button className="btn" onClick={()=>setSelected(null)}>닫기</button></section>}
    <div className="camera-frame-grid">{frames.data.map(frame=><button className="card" key={frame.id} onClick={()=>setSelected(frame.id)}>
      <img loading="lazy" src={base+'/'+frame.id+'/image'} alt="" /><strong>{frame.imagePath.split('/').pop()}</strong>
      <span>{frame.split} · {frame.width} × {frame.height}</span></button>)}</div>
    {entry.frameCount > 50 && <nav aria-label="프레임 페이지">
      <button className="btn" disabled={!offset} onClick={()=>page(offset-50)}>이전</button>
      <button className="btn" disabled={offset+50>=entry.frameCount} onClick={()=>page(offset+50)}>다음</button></nav>}
  </main>;
}

import { useEffect, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router';
import { AppMark } from '@/components/AppMark';
import { Icon } from '@/components/Icon';
import { describeError, getJson, postJson } from '@/api/http';
import { type NativeScene, PAGE_SIZE } from '@/features/scenes/catalogFrames';
import { sensorLabel, type RegisteredDataset } from '@/features/scenes/registeredLibrary';
import { SearchIndexStatus } from '@/features/scenes/SearchIndexStatus';

export default function NativeFrameLibrary({entry}: {entry: RegisteredDataset}) {
  const [params, setParams] = useSearchParams();
  const search = (params.get('q') ?? '').trim();
  const [term, setTerm] = useState(search);
  useEffect(() => setTerm(search), [search]);
  const requestedPage = Number(params.get('page'));
  const page = Number.isSafeInteger(requestedPage) && requestedPage>0 ? requestedPage : 1;
  const offset = (page - 1) * PAGE_SIZE;
  const base='/api/datasets/'+entry.id+'/camera-frames';
  const query = useQuery({queryKey:['native-scenes', entry.id, offset, search],queryFn:({signal})=>
    getJson<NativeScene[]>(base+'/scenes?'+new URLSearchParams({offset:String(offset),q:search}),signal)});
  const lidar = entry.sensorKind === 'lidar';
  const [checked,setChecked] = useState<number[]>([]);
  const [submitted,setSubmitted] = useState<number[]>([]);
  type PhotoStatus = {frameId:number; status:string};
  const batch = useMutation({
    mutationFn:(frameIds:number[])=>postJson<PhotoStatus[]>(base+'/labels/batch',{frameIds}),
    onSuccess:(_,frameIds)=>setSubmitted([...frameIds]),
  });
  const progress=useQuery({
    queryKey:['photo-label-status',entry.id,submitted,batch.submittedAt],
    queryFn:()=>postJson<PhotoStatus[]>(base+'/labels/batch/status',{frameIds:submitted}),
    enabled:submitted.length>0,
    refetchInterval:q=>q.state.status==='error' || q.state.data?.some(f=>['PENDING','RUNNING'].includes(f.status)) ? 3000 : false,
  });
  const latest = progress.data ?? batch.data;
  const scenes = query.data ?? [];
  const count = scenes[0]?.total ?? 0;
  const pages = Math.max(1, Math.ceil(count / PAGE_SIZE));
  const setPage = (n: number) => setParams({dataset: String(entry.id), page: String(n), ...(search ? {q:search} : {})});
  function submit(value: string) {
    const q = value.trim();
    setParams(q ? {dataset: String(entry.id), q} : {dataset: String(entry.id)});
  }
  return <div className="app app--lib">
    <header className="toolbar">
      <div className="tb-left"><AppMark to="/datasets"/></div><div/>
      <nav className="tb-right" aria-label="주 메뉴"><Link className="btn plain" to="/datasets">데이터 목록</Link>
        <Link className="btn primary" to="/uploads">데이터 업로드</Link></nav>
    </header>
    <main className="library" id="main"><div className="lib">
      <section className="lib-hero">
        <div className="lib-eyebrow"><strong>{entry.name} · {sensorLabel[entry.sensorKind]}</strong>
          <Link className="btn sm" to="/datasets">데이터셋 변경</Link><span>{entry.frameCount}프레임</span></div>
        <h1 className="lib-title">어떤 주행 장면을 찾고 있나요?</h1>
        <p className="lib-lead">{lidar ? '씬을 선택해 실측 LiDAR로 3D 박스를 생성하세요.' : '사진을 선택해 해당 사진의 3D 박스를 생성하세요.'}</p>
        <form className="searchfield" role="search" onSubmit={e => {e.preventDefault(); submit(term);}}>
          <Icon name="search"/><label className="sr-only" htmlFor="frame-q">장면 설명으로 검색</label>
          <input id="frame-q" type="search" value={term} maxLength={500} placeholder="예: rainy night road, parking lot" onChange={e=>setTerm(e.target.value)}/>
          <button className="btn primary sm" disabled={!term.trim()}>검색</button>
        </form>
        <SearchIndexStatus datasetId={entry.id} catalog/>
      </section>
      <section aria-label={lidar ? '씬 목록' : '사진 목록'}>
        {!lidar && <div className="photo-selection">
          <div><strong>사진 {checked.length}장 선택</strong>
            <button className="btn plain sm" disabled={!checked.length || batch.isPending} onClick={()=>setChecked([])}>선택 해제</button>
            <button className="btn primary sm" disabled={!checked.length || batch.isPending} onClick={()=>batch.mutate(checked)}>
              {batch.isPending ? '접수 중…' : '선택한 사진 3D 라벨 생성'}</button></div>
          {latest && <p role="status">최근 요청 {latest.length}장 · 완료 {latest.filter(v=>v.status==='COMPLETED').length} ·
            대기 {latest.filter(v=>v.status==='PENDING').length} · 실행 중 {latest.filter(v=>v.status==='RUNNING').length} ·
            실패 {latest.filter(v=>v.status==='FAILED').length}</p>}
          {(batch.isError || progress.isError) && <p role="alert">{describeError(batch.error ?? progress.error)}</p>}
        </div>}
        <div className="lib-bar"><h2>{search ? '검색 결과' : lidar ? '모든 씬' : '모든 사진'} <span className="count">{count}</span></h2>
          {search && <button className="btn plain sm" onClick={()=>submit('')}>{lidar ? '모든 씬 보기' : '모든 사진 보기'}</button>}</div>
        {query.isPending ? <p role="status">씬을 불러오는 중…</p> : query.isError ? <div role="alert">{describeError(query.error)} <button className="btn" onClick={()=>void query.refetch()}>다시 시도</button></div> :
          scenes.length === 0 ? <p className="empty">{search ? '검색 결과가 없어요.' : '등록된 씬이 없어요.'} {page>1 && <button className="btn" onClick={()=>setPage(1)}>첫 페이지</button>}</p> :
          <div className="grid">{scenes.map(scene=>{
            const selection = new URLSearchParams({scene:String(scene.id)});
            const path = '/datasets/'+entry.id+'/frames?'+selection;
            const name = scene.name;
            return <article className="card label-entry" key={scene.id}>
              {!lidar && <label className="photo-check"><input type="checkbox" aria-label={name+' 선택'} checked={checked.includes(scene.id)}
                disabled={batch.isPending || (!checked.includes(scene.id) && checked.length>=1000)}
                onChange={()=>setChecked(ids=>ids.includes(scene.id) ? ids.filter(id=>id!==scene.id) : [...ids,scene.id])}/> 선택</label>}
              <Link className="card-hit" to={path} aria-label={name+' 열기'}>
                <span className="card-thumb"><img loading="lazy" src={base+'/'+scene.id+'/image'} alt=""/></span>
                <span className="card-body"><strong className="card-name">{name}</strong>
                  <span className="card-meta">{lidar ? '주행 씬 · '+scene.frames+'프레임' : '사진 1장'} · {sensorLabel[entry.sensorKind]}</span></span>
              </Link>
              <div className="label-entry-actions"><Link className="btn primary sm" to={path+'#labels'} aria-label={name+' 3D 라벨 생성'}>3D 라벨 생성</Link>
                <small>{lidar ? '실측 LiDAR' : '카메라 깊이 추정'}</small></div>
            </article>;
          })}</div>}
        {pages > 1 && <nav className="label-pagination" aria-label="목록 페이지">
          <button className="btn" disabled={page<=1} onClick={()=>setPage(page-1)}>이전</button><span>{page} / {pages}</span>
          <button className="btn" disabled={page>=pages} onClick={()=>setPage(page+1)}>다음</button></nav>}
      </section>
    </div></main>
  </div>;
}

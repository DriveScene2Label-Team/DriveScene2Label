import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useParams, useSearchParams } from 'react-router';
import { describeError, getJson, requestJson } from '@/api/http';
import { searchUrl } from '@/app/urls';
import { registeredLibraryQuery } from '@/features/scenes/registeredLibrary';

type Entry = {id:number; path:string; location:string; kind:string; schema:Record<string,unknown>; image:string|null; review:boolean};
type Page = {entries:Entry[]; total:number; pending:number; canReview:boolean};
type Photo = {id:number; path:string};

export default function UploadSchemaPage() {
  const {id} = useParams();
  const [params] = useSearchParams();
  const frame = params.get('frame');
  const [onlyReview,setOnlyReview] = useState(!frame);
  const [offset,setOffset] = useState(0);
  const [editing,setEditing] = useState<number>();
  const [term,setTerm] = useState('');
  const [selected,setSelected] = useState('');
  const client = useQueryClient();
  const library = useQuery(registeredLibraryQuery());
  const dataset = library.data?.find(row=>String(row.id)===id);
  const base = '/api/datasets/'+id+'/schema';
  const query = useQuery({queryKey:['upload-schema',id,offset,onlyReview,frame], queryFn:({signal})=>{
    const search = new URLSearchParams({review:String(onlyReview),offset:String(offset)});
    if (frame) search.set('frame',frame);
    return getJson<Page>(base+'?'+search,signal);
  }});
  const photos = useQuery({queryKey:['upload-schema-photos',id,term],enabled:editing!=null,
    queryFn:({signal})=>getJson<Photo[]>(base+'/photos?'+new URLSearchParams({q:term}),signal)});
  const save = useMutation({
    mutationFn:({entry,image}:{entry:number;image:string|null})=>requestJson(base+'/'+entry,{method:'PUT',body:{image}}),
    onSuccess:async ()=>{
      setEditing(undefined);
      setOffset(0);
      await client.invalidateQueries({queryKey:['upload-schema',id]});
    },
  });
  return <div className="app app--lib">
    <header className="toolbar"><div className="tb-left"><Link className="btn" to="/datasets">데이터 목록</Link></div></header>
    <main className="library" id="main"><div className="lib">
      <h1>{dataset?.name ?? '파일 구조'}</h1>
      {dataset?.frameCount ? <Link className="btn" to={searchUrl(dataset.id)}>등록된 사진 열기</Link> : null}
      {frame && <Link className="btn" to={'/datasets/'+id+'/schema'} onClick={()=>{setOffset(0);setOnlyReview(true);}}>전체 구조 보기</Link>}
      {query.isPending && <p role="status">파일 구조를 불러오는 중…</p>}
      {query.isError && <p role="alert">{describeError(query.error)}</p>}
      {query.data && <>
        {!frame && <label><input type="checkbox" checked={onlyReview} onChange={e=>{
          setOnlyReview(e.target.checked);setOffset(0);setEditing(undefined);
        }}/> 확인이 필요한 항목만 보기 ({query.data.pending})</label>}
        {!query.data.entries.length && <p>{frame ? '이 사진에 연결된 라벨 파일이 없어요.' : '표시할 항목이 없어요.'}</p>}
        {query.data.entries.map(entry=><section className="group" key={entry.id}>
          <h2 className="group-title">{entry.path} {entry.location && ' · '+entry.location}</h2>
          <a className="link" href={base+'/'+entry.id+'/source'}>원본 받기</a>
          {entry.image && <p>연결된 사진 · {entry.image}</p>}
          {Object.keys(entry.schema).length>0 && <details><summary>자동 인식한 구조</summary>
            <pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{JSON.stringify(entry.schema,null,2)}</pre>
          </details>}
          {entry.review && query.data.canReview && <div>
            {editing===entry.id ? <>
              <label>사진 검색 <input value={term} maxLength={512} onChange={e=>{setTerm(e.target.value);setSelected('');}} /></label>
              <select aria-label="연결할 사진" value={selected} onChange={e=>setSelected(e.target.value)}>
                <option value="">사진 선택</option>
                {photos.data?.map(photo=><option value={photo.path} key={photo.id}>{photo.path}</option>)}
              </select>
              {photos.isError && <p role="alert">{describeError(photos.error)}</p>}
              <button className="btn primary" disabled={!selected||save.isPending}
                onClick={()=>save.mutate({entry:entry.id,image:selected})}>연결 저장</button>
              <button className="btn plain" disabled={save.isPending} onClick={()=>setEditing(undefined)}>취소</button>
            </> : <button className="btn" onClick={()=>{setEditing(entry.id);setTerm('');setSelected('');}}>사진 연결 확인</button>}
            <button className="btn plain" disabled={save.isPending} onClick={()=>save.mutate({entry:entry.id,image:null})}>연결 없이 보관</button>
          </div>}
        </section>)}
        {save.isError && <p role="alert">{describeError(save.error)}</p>}
        {(offset > 0 || offset+25 < query.data.total) && <nav aria-label="파일 목록 페이지">
          <button className="btn" disabled={offset===0} onClick={()=>setOffset(offset-25)}>이전</button>
          <button className="btn" disabled={offset+25>=query.data.total} onClick={()=>setOffset(offset+25)}>다음</button>
        </nav>}
      </>}
    </div></main>
  </div>;
}

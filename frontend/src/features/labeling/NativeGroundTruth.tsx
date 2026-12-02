import { useQuery } from '@tanstack/react-query';
import { toApiError } from '@/api/http';

type Rect = [number, number, number, number];
export interface NativeBox { name: string; box?: Rect; footprint?: [number, number][] }
export function useNativeGroundTruth(path: string|null, enabled: boolean, lidar: boolean) {
  return useQuery({queryKey:['native-ground-truth',path], enabled:!!path && enabled,
    queryFn:async ({signal}):Promise<NativeBox[]> => {
      const url=path+'/boxes';
      const response=await fetch(url,{signal});
      if (!response.ok) throw await toApiError(response,url);
      if (lidar) {
        const raw: Record<string, {class:string;'3d_points':[number,number,number][]}> = await response.json();
        return Object.values(raw).filter(b=>Array.isArray(b['3d_points']) && b['3d_points'].length===8)
          .map(b=>({name:b.class,footprint:b['3d_points'].slice(0,4).map(([x,y])=>[x,y])}));
      }
      return (await response.text()).split(/\r?\n/).flatMap(line=>{
        const fields=line.trim().split(/\s+/);
        const box=fields.slice(4,8).map(Number) as Rect;
        const name=fields[0];
        return fields.length>=15 && name && name!=='DontCare' && box.every(Number.isFinite) ? [{name,box}]:[];
      });
    }});
}

export function GroundPlane({truth,predicted,names}: {truth: NativeBox[]; predicted: NativeBox[]; names:boolean}) {
  return <svg viewBox="-40 -90 80 100" className="native-bev" aria-label="전방 카메라 좌표 기준 3D 박스 평면도" role="img">
    {Array.from({length:11},(_,i)=><line key={i} x1="-40" x2="40" y1={10-i*10} y2={10-i*10} stroke="#354957" strokeWidth=".15"/>)}
    <line x1="0" x2="0" y1="-90" y2="10" stroke="#536777" strokeWidth=".15"/>
    <circle r="0.8" fill="white"/><text x="1" y="3" fontSize="2.3" fill="white">카메라 · 10 m 간격</text>
    {[{boxes:truth,color:'#53e2a5'},{boxes:predicted,color:'#68adff'}].map(({boxes,color})=>
      boxes.map((b,i)=>b.footprint?.[0] ? <g key={color+i}>
        <polygon points={b.footprint.map(v=>[-v[1],-v[0]].join(',')).join(' ')} fill={color} fillOpacity=".14" stroke={color} strokeWidth=".25"/>
        {names && <text x={-b.footprint[0][1]} y={-b.footprint[0][0]} fontSize="1.7" fill={color}>{b.name}</text>}
      </g>:null))}
  </svg>;
}

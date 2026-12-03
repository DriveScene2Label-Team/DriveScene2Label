import { useQuery } from '@tanstack/react-query';
import { toApiError } from '@/api/http';
import { canonicalCorners, kittiCameraOffset, kittiCorners, type Vec3 } from '@/features/world3d/geometry';

type Rect = [number, number, number, number];
/** Source GT box: 2D rectangle (KITTI), plan footprint and, when the source has 3D, canonical camera-view corners. */
export interface NativeBox { name: string; box?: Rect; footprint?: [number, number][]; cuboid?: Vec3[] }
const ring = (c: Vec3[]) => [0, 2, 6, 4].map(i => [c[i]![0], c[i]![1]] as [number, number]);

export function useNativeGroundTruth(path: string|null, enabled: boolean, lidar: boolean) {
  return useQuery({queryKey:['native-ground-truth',path], enabled:!!path && enabled,
    queryFn:async ({signal}):Promise<NativeBox[]> => {
      const url=path+'/boxes';
      const response=await fetch(url,{signal});
      if (!response.ok) throw await toApiError(response,url);
      if (lidar) {
        // A2D2 label3D: `3d_points` are the 8 corners in the camera-view frame (forward, left, up).
        const raw: Record<string, {class:string;'3d_points':[number,number,number][]}> = await response.json();
        return Object.values(raw).filter(b=>Array.isArray(b['3d_points']) && b['3d_points'].length===8)
          .map(b=>{
            const corners=canonicalCorners(b['3d_points']) ?? undefined;
            return {name:b.class,footprint:corners ? ring(corners) : b['3d_points'].slice(0,4).map(([x,y])=>[x,y]),cuboid:corners};
          });
      }
      const rows=(await response.text()).split(/\r?\n/).flatMap(line=>{
        const fields=line.trim().split(/\s+/);
        const box=fields.slice(4,8).map(Number) as Rect;
        const name=fields[0];
        return fields.length>=15 && name && name!=='DontCare' && box.every(Number.isFinite) ? [{name,box,fields}]:[];
      });
      // KITTI 3D fields are in the rectified reference camera; shift to the color camera like kitti_center_metrics.
      let offset: Vec3 = [0,0,0];
      if (rows.some(r=>kittiCorners(r.fields))) {
        const calibration=await fetch(path+'/calibration',{signal}).catch(()=>null);
        if (calibration?.ok) offset=kittiCameraOffset(await calibration.text());
      }
      return rows.map(({name,box,fields})=>{
        const corners=kittiCorners(fields,offset);
        return corners ? {name,box,cuboid:corners,footprint:ring(corners)} : {name,box};
      });
    }});
}

/** A predicted footprint on the plan view; `index` is the original label index used by the review (FR-05). */
export interface PlanBox extends NativeBox { index: number; selected?: boolean; deleted?: boolean }

const points = (footprint: [number, number][]) => footprint.map(v=>[-v[1],-v[0]].join(',')).join(' ');

export function GroundPlane({truth,predicted,names,onSelect}: {
  truth: NativeBox[]; predicted: PlanBox[]; names:boolean; onSelect?: (index: number, additive: boolean) => void;
}) {
  return <svg viewBox="-40 -90 80 100" className="native-bev" aria-label="전방 카메라 좌표 기준 3D 박스 평면도" role="group">
    {Array.from({length:11},(_,i)=><line key={i} x1="-40" x2="40" y1={10-i*10} y2={10-i*10} stroke="#354957" strokeWidth=".15"/>)}
    <line x1="0" x2="0" y1="-90" y2="10" stroke="#536777" strokeWidth=".15"/>
    <circle r="0.8" fill="white"/><text x="1" y="3" fontSize="2.3" fill="white">카메라 · 10 m 간격</text>
    {truth.map((b,i)=>b.footprint?.[0] ? <g key={'gt'+i} className="bev-gt">
      <polygon points={points(b.footprint)} fill="#53e2a5" fillOpacity=".14" stroke="#53e2a5" strokeWidth=".25"/>
      {names && <text x={-b.footprint[0][1]} y={-b.footprint[0][0]} fontSize="1.7" fill="#53e2a5">{b.name}</text>}
    </g>:null)}
    {predicted.map(b=>b.footprint?.[0] ? <g key={'pred'+b.index}
      className={'bev-pred'+(b.selected?' is-selected':'')+(b.deleted?' is-deleted':'')}
      {...(onSelect ? {role:'button', tabIndex:0, 'aria-pressed':!!b.selected,
        'aria-label':`평면도 예측 ${b.name}${b.deleted?' · 삭제됨':''}`,
        onClick:(e: React.MouseEvent)=>{e.stopPropagation(); onSelect(b.index,e.shiftKey||e.ctrlKey||e.metaKey);},
        onKeyDown:(e: React.KeyboardEvent)=>{if(e.key==='Enter'||e.key===' '){e.preventDefault(); onSelect(b.index,e.shiftKey);}}} : {})}>
      <polygon points={points(b.footprint)}/>
      {names && <text x={-b.footprint[0][1]} y={-b.footprint[0][0]} fontSize="1.7">{b.name}</text>}
    </g>:null)}
  </svg>;
}

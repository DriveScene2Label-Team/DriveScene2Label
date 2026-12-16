import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import CameraFramesPage from './CameraFramesPage';

afterEach(()=>vi.unstubAllGlobals());

it('shows the adjusted tracks of the displayed real LiDAR sample, including track zero', async () => {
  vi.stubGlobal('fetch', async (url:string) => {
    if (url.endsWith('/library')) return Response.json([{id:13,name:'drive',version:'a2d2-front',sensorKind:'lidar',frameCount:1}]);
    if (url.includes('?offset=')) return Response.json([{id:8,imagePath:'8.png',width:640,height:480,hasMask:false,hasBoxes:false}]);
    if (url.endsWith('/label')) return Response.json({frameId:8,status:'COMPLETED',errorCode:null,
      result:{width:640,height:480,elapsedSeconds:1,geometryVersion:2,isKeyframe:true,parkingTrackIds:[0,9],
        scene3d:{keyframes:6,boxes:12,elapsedSeconds:10},labels:[]}});
    throw Error(url);
  });
  render(<MemoryRouter initialEntries={['/datasets/13/frames?frame=1&view=camera']}>
    <QueryClientProvider client={new QueryClient()}><Routes>
      <Route path="/datasets/:id/frames" element={<CameraFramesPage/>}/>
    </Routes></QueryClientProvider>
  </MemoryRouter>);
  expect(await screen.findByText(/주차 방향 자동 보정 · 2개 \(트랙 0, 9\)/)).toBeTruthy();
});

it.each([['camera','kitti-object-camera'],['lidar','a2d2-front']])('opens the first %s frame with working label controls',async(sensorKind, version)=>{
  const posts:string[]=[];
  const dataset={id:12,name:'test.zip',version,sensorKind,frameCount:2};
  const frames=[11,12].map(id=>({id,imagePath:id+'.png',width:640,height:480,hasMask:false,hasBoxes:false}));
  vi.stubGlobal('fetch',async(url:string,init?:RequestInit)=>{
    if(url.endsWith('/library')) return Response.json([dataset]);
    if(url.includes('?offset=')) return Response.json(frames);
    if(url.endsWith('/label')) {
      if(init?.method==='POST') posts.push(url);
      return Response.json({status:init?.method==='POST'?'PENDING':'IDLE',result:null});
    }
    throw Error(url);
  });
  render(<MemoryRouter initialEntries={['/datasets/12/frames?frame=1']}><QueryClientProvider client={new QueryClient()}>
    <Routes><Route path="/datasets/:id/frames" element={<CameraFramesPage/>}/></Routes>
  </QueryClientProvider></MemoryRouter>);
  expect(await screen.findByRole('group',{name:/11.png 카메라/})).toBeTruthy();
  expect(screen.getByText(sensorKind==='lidar'?'KISS-ICP → VESPA 8class':'UniDepth V2 → VESPA 8class')).toBeTruthy();
  const button=screen.getByRole('button',{name:'3D 라벨 생성하기'});
  await waitFor(()=>expect(button.hasAttribute('disabled')).toBe(false));
  fireEvent.click(button);
  await waitFor(()=>expect(posts).toEqual(['/api/datasets/12/camera-frames/11/label']));
  fireEvent.click(screen.getByRole('button',{name:'다음 프레임'}));
  expect(await screen.findByRole('group',{name:/12.png 카메라/})).toBeTruthy();
});

it('queues only the selected scene, including when its representative frame has a legacy 2D result',async()=>{
  const posts:string[]=[];
  vi.stubGlobal('fetch',async(url:string,init?:RequestInit)=>{
    if(url.endsWith('/library')) return Response.json([{id:8,name:'CamVid',version:'camvid-segnet',sensorKind:'camera',frameCount:4}]);
    if(url.endsWith('/scenes/3')) return Response.json({id:3,name:'0006R0',frames:2,total:1});
    if(url.endsWith('/scenes/3/frames?offset=0')) return Response.json([3,4].map(id=>({id,imagePath:id+'.png',width:640,height:360})));
    if(url.endsWith('/scenes/3/label')) {
      if(init?.method==='POST') posts.push(url);
      return Response.json({total:2,completed:0,pending:posts.length?2:0,running:0,failed:0});
    }
    if(url.endsWith('/3/label')) return Response.json({status:'COMPLETED',result:{labels:[],elapsedSeconds:1}});
    throw Error(url);
  });
  render(<MemoryRouter initialEntries={['/datasets/8/frames?scene=3']}><QueryClientProvider client={new QueryClient()}>
    <Routes><Route path="/datasets/:id/frames" element={<CameraFramesPage/>}/></Routes>
  </QueryClientProvider></MemoryRouter>);
  expect(await screen.findByText('선택한 씬의 2프레임')).toBeTruthy();
  const button=await screen.findByRole('button',{name:'3D 라벨 생성하기'});
  await waitFor(()=>expect(button.hasAttribute('disabled')).toBe(false));
  fireEvent.click(button);
  await waitFor(()=>expect(posts).toEqual(['/api/datasets/8/camera-frames/scenes/3/label']));
});

it('reviews predicted boxes: delete, undo, save once and guard leaving with unsaved changes',async()=>{
  const puts:unknown[]=[];
  const corners=(x:number)=>[[x,10],[x+40,10],[x+40,90],[x,90],[x+4,14],[x+36,14],[x+36,86],[x+4,86]];
  const result={width:640,height:480,elapsedSeconds:1,geometryVersion:2,labels:[
    {name:'car',score:1,box:[100,10,140,90],projectedCorners:corners(100),footprint:[[21.4,-1],[21.4,1],[25,1],[25,-1]]},
    {name:'pedestrian',score:1,box:[10,10,50,90],projectedCorners:corners(10),footprint:[[7.2,-1],[7.2,1],[8,1],[8,-1]]}]};
  let review={resultKey:'k1',version:2,deleted:[] as {index:number;reason:string|null}[],staleCount:0};
  vi.stubGlobal('fetch',async(url:string,init?:RequestInit)=>{
    if(url.endsWith('/library')) return Response.json([{id:12,name:'kitti.zip',version:'kitti-object-camera',sensorKind:'camera',frameCount:2}]);
    if(url.includes('?offset=')) return Response.json([11,12].map(id=>({id,imagePath:id+'.png',width:640,height:480,hasMask:false,hasBoxes:false})));
    if(url.endsWith('/label/review')) {
      const body=JSON.parse(String(init?.body));
      puts.push(body);
      review={...review,version:review.version+1,deleted:body.changes.filter((c:{deleted:boolean})=>c.deleted).map((c:{index:number;reason:string})=>({index:c.index,reason:c.reason}))};
      return Response.json({...review,applied:body.changes.length});
    }
    if(url.endsWith('/label')) return Response.json({frameId:11,status:'COMPLETED',errorCode:null,result,review});
    throw Error(url);
  });
  render(<MemoryRouter initialEntries={['/datasets/12/frames?frame=1']}><QueryClientProvider client={new QueryClient()}>
    <Routes><Route path="/datasets/:id/frames" element={<CameraFramesPage/>}/></Routes>
  </QueryClientProvider></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:/^객체/}));
  const rows=await screen.findAllByRole('button',{pressed:false,name:/· 활성/});
  expect(rows.map(r=>r.textContent)).toEqual(['pedestrian7.2 m · 활성','car21.4 m · 활성']);
  expect(screen.queryByText(/100점/)).toBeNull();
  const save=screen.getByRole('button',{name:'저장'});
  expect(save.hasAttribute('disabled')).toBe(true);

  fireEvent.click(rows[0]!);
  expect(screen.getByRole('button',{name:'예측 pedestrian · 7.2 m'}).getAttribute('aria-pressed')).toBe('true');
  fireEvent.keyDown(window,{key:'Delete'});
  expect(await screen.findByText('저장 안 됨 1건')).toBeTruthy();
  fireEvent.keyDown(window,{key:'z',ctrlKey:true});
  await waitFor(()=>expect(screen.queryByText(/저장 안 됨/)).toBeNull());

  fireEvent.click(screen.getByRole('button',{name:'car 21.4 m 삭제'}));
  expect(screen.getByText('저장 안 됨 1건')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'다음 프레임'}));
  const dialog=await screen.findByRole('alertdialog');
  expect(dialog.textContent).toContain('저장하지 않은 변경 1건');
  fireEvent.click(screen.getByRole('button',{name:'취소'}));
  await waitFor(()=>expect(screen.queryByRole('alertdialog')).toBeNull());
  expect(screen.getByRole('group',{name:/11.png 카메라/})).toBeTruthy();

  fireEvent.click(screen.getByRole('button',{name:'저장'}));
  await waitFor(()=>expect(puts).toEqual([{resultKey:'k1',expectedVersion:2,changes:[{index:0,deleted:true,reason:'FALSE_POSITIVE'}]}]));
  await waitFor(()=>expect(screen.queryByText(/저장 안 됨/)).toBeNull());
  expect(screen.getByText(/활성 1 · 삭제 1 · 선택 0 · v3/)).toBeTruthy();
  expect(screen.getByRole('button',{name:'car 21.4 m 복원'})).toBeTruthy();
});

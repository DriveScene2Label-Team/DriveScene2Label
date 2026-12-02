import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import CameraFramesPage from './CameraFramesPage';

afterEach(()=>vi.unstubAllGlobals());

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
  render(<MemoryRouter initialEntries={['/datasets/12/frames']}><QueryClientProvider client={new QueryClient()}>
    <Routes><Route path="/datasets/:id/frames" element={<CameraFramesPage/>}/></Routes>
  </QueryClientProvider></MemoryRouter>);
  expect(await screen.findByRole('img',{name:/11.png 카메라/})).toBeTruthy();
  expect(screen.getByText(sensorKind==='lidar'?'KISS-ICP → VESPA 8class':'Grounding DINO + SAM')).toBeTruthy();
  const button=screen.getByRole('button',{name:'라벨 생성하기'});
  await waitFor(()=>expect(button.hasAttribute('disabled')).toBe(false));
  fireEvent.click(button);
  await waitFor(()=>expect(posts).toEqual(['/api/datasets/12/camera-frames/11/label']));
  fireEvent.click(screen.getByRole('button',{name:'다음 프레임'}));
  expect(await screen.findByRole('img',{name:/12.png 카메라/})).toBeTruthy();
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import DatasetCatalogPage from './DatasetCatalogPage';

vi.mock('@/app/deployment', () => ({springUploads: true}));
afterEach(() => vi.unstubAllGlobals());

it('hides a confirmed dataset while the deletion request is still in flight', async () => {
  let finish!: () => void;
  let present = true;
  const data = {id:42,name:'확인용.zip',version:'camvid-segnet',sensorKind:'camera',hasCamera:true,hasLabels:true,
    sceneCount:0,frameCount:4,fileCount:8,sizeBytes:850000,canDelete:true};
  vi.stubGlobal('confirm',()=>true);
  vi.stubGlobal('fetch',vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method==='DELETE') {
      expect(url).toBe('/api/datasets/42?defer=true');
      await new Promise<void>(resolve=>{finish=resolve});
      present=false;
      return Response.json({status:'DELETING'},{status:202});
    }
    return Response.json(url.endsWith('/library') ? (present?[data]:[]) : {usedBytes:0,reservedBytes:0,limitBytes:20e9});
  }));
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><DatasetCatalogPage /></QueryClientProvider></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:/확인용.*데이터 삭제/}));
  await waitFor(()=>expect(screen.queryByRole('link',{name:'확인용 데이터 확인'})).toBeNull());
  expect(present).toBe(true);
  await act(async()=>finish());
  expect(await screen.findByText('표시할 데이터셋이 없어요')).toBeTruthy();
});

it('filters real and virtual LiDAR and keeps an empty upload manageable by name', async () => {
  const records = [
    {id: 7, name: 'v1.0-mini.tgz', sensorKind: 'lidar', hasLabels: true, sceneCount: 10, frameCount: 404, canDelete: false},
    {id: 6, name: '카메라.zip', sensorKind: 'camera', hasLabels: false, sceneCount: 0, frameCount: 0, canDelete: true},
  ];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(url.endsWith('/library')
    ? records.map(d => ({...d, sizeBytes: 1000, version: 'v1.0-mini', fileCount: d.id === 7 ? 31206 : 0, hasCamera: true, hasRadar: d.id === 7, convertedInput: d.id === 6}))
    : {usedBytes: 1000, reservedBytes: 0, limitBytes: 20e9})));
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><DatasetCatalogPage /></QueryClientProvider></MemoryRouter>);
  expect((await screen.findByRole('link', {name: 'nuScenes · v1.0-mini 데이터 확인'})).getAttribute('href')).toBe('/scenes?dataset=7');
  expect(screen.getByText('레이더')).toBeTruthy();
  expect(screen.getAllByText('31,206').length).toBe(2);
  const search = screen.getByRole('searchbox');
  fireEvent.change(search, {target: {value: '레이더'}});
  expect(screen.queryByRole('heading', {name: '카메라'})).toBeNull();
  fireEvent.change(search, {target: {value: ''}});
  fireEvent.click(screen.getByRole('button', {name: 'LiDAR 없음'}));
  expect(screen.queryByRole('link', {name: 'nuScenes · v1.0-mini 데이터 확인'})).toBeNull();
  expect(screen.getByRole('button', {name: '카메라.zip (#6) 데이터 삭제'})).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name: 'LiDAR 포함'}));
  expect(screen.queryByRole('button', {name: '카메라.zip (#6) 데이터 삭제'})).toBeNull();
  expect(screen.getByText('3D 박스')).toBeTruthy();
});

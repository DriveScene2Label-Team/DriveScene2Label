import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import DatasetCatalogPage from './DatasetCatalogPage';

vi.mock('@/app/deployment', () => ({springUploads: true}));
afterEach(() => vi.unstubAllGlobals());

it('filters real and virtual LiDAR and keeps an empty upload manageable by name', async () => {
  const records = [
    {id: 7, name: 'v1.0-mini.tgz', sensorKind: 'lidar', hasLabels: true, sceneCount: 10, frameCount: 404, canDelete: false},
    {id: 6, name: '카메라.zip', sensorKind: 'camera', hasLabels: false, sceneCount: 0, frameCount: 0, canDelete: true},
  ];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(url.endsWith('/library')
    ? records.map(d => ({...d, sizeBytes: 1000, version: 'v1.0-mini'}))
    : {usedBytes: 1000, reservedBytes: 0, limitBytes: 20e9})));
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><DatasetCatalogPage /></QueryClientProvider></MemoryRouter>);
  expect((await screen.findByRole('link', {name: 'v1.0-mini.tgz'})).getAttribute('href')).toBe('/scenes?dataset=7');
  fireEvent.click(screen.getByRole('button', {name: 'LiDAR 없음'}));
  expect(screen.queryByText('v1.0-mini.tgz')).toBeNull();
  expect(screen.getByRole('button', {name: '카메라.zip (#6) 데이터 삭제'})).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name: 'LiDAR 포함'}));
  expect(screen.queryByText('카메라.zip')).toBeNull();
  expect(screen.getByText('원본 라벨 있음')).toBeTruthy();
});

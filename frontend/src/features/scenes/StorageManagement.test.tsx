import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { DeleteDataButton, StorageUsage } from './StorageManagement';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('shows personal uploaded bytes in the gauge and separates pending reservations', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({usedBytes: 5e9, reservedBytes: 1e9, limitBytes: 20e9})));
  render(<QueryClientProvider client={new QueryClient()}><StorageUsage /></QueryClientProvider>);
  const gauge = await screen.findByRole('progressbar', {name: '내 저장 공간 사용량'});
  expect(gauge.getAttribute('value')).toBe('5000000000');
  expect(gauge.getAttribute('max')).toBe('20000000000');
  expect(screen.getByText('5 GB / 20 GB')).toBeTruthy();
});

it('deletes only the confirmed scene in its dataset', async () => {
  const request = vi.fn().mockResolvedValue(new Response(null, {status: 204}));
  vi.stubGlobal('fetch', request);
  const confirm = vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<QueryClientProvider client={new QueryClient()}><DeleteDataButton datasetId={6} sceneId={15} name="scene-0001" /></QueryClientProvider>);
  const button = screen.getByRole('button', {name: 'scene-0001 씬 삭제'});
  fireEvent.click(button);
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(button);
  await waitFor(() => expect(request).toHaveBeenCalledWith('/api/datasets/6/scenes/15', expect.objectContaining({method:'DELETE'})));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('scene-0001'));
});

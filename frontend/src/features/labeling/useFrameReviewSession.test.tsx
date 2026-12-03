import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { useFrameReview } from '@/stores/frameReview';
import type { State } from './CatalogFramePrediction';
import { toReviewBoxes } from './reviewModel';
import { useFrameReviewSession } from './useFrameReviewSession';

afterEach(() => vi.unstubAllGlobals());

const labels = [10, 100].map(x => ({ name: 'car', score: 1, box: [x, 10, x + 40, 90] as [number, number, number, number],
  projectedCorners: [[x,10],[x+40,10],[x+40,90],[x,90],[x+4,14],[x+36,14],[x+36,86],[x+4,86]] as [number, number][] }));
const boxes = toReviewBoxes(labels);
const state = (frameId: number): State => ({ frameId, status: 'COMPLETED', errorCode: null,
  result: { width: 640, height: 480, elapsedSeconds: 1, labels },
  review: { resultKey: `result-${frameId}`, version: 0, deleted: [], staleCount: 0 } });

function session() {
  let respond!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { respond = resolve; })));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  for (const frame of [11, 12]) client.setQueryData(['catalog-frame-label', `/api/datasets/12/camera-frames/${frame}`], state(frame));
  const hook = renderHook(({ frameId, label }: { frameId: number; label: State }) => useFrameReviewSession({
    path: `/api/datasets/12/camera-frames/${frameId}`, frameId, state: label, boxes, busy: false, playing: false,
  }), { initialProps: { frameId: 11, label: state(11) },
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> });
  return { ...hook, client, respond: (response: Response) => respond(response) };
}

it('locks editing and navigation during a save, then retains changes and unlocks after failure', async () => {
  const hook = session();
  act(() => { useFrameReview.getState().remove([0]); hook.result.current.submit(); });
  await waitFor(() => expect(hook.result.current.saving).toBe(true));
  expect(hook.result.current.editable).toBe(false);
  const leave = vi.fn();
  act(() => hook.result.current.guard(leave));
  expect(leave).not.toHaveBeenCalled();
  expect(hook.result.current.dialog).toBeNull();
  await act(async () => hook.respond(Response.json({ code: 'HTTP_500', message: 'retry' }, { status: 500 })));
  await waitFor(() => expect(hook.result.current.saving).toBe(false));
  expect(hook.result.current.editable).toBe(true);
  expect(useFrameReview.getState().pending.get(0)?.deleted).toBe(true);
});

it.each([200, 409])('does not apply a late %s save response to a different frame', async status => {
  const hook = session();
  const leave = vi.fn();
  act(() => { useFrameReview.getState().remove([0]); hook.result.current.submit(leave); });
  await waitFor(() => expect(hook.result.current.saving).toBe(true));
  hook.rerender({ frameId: 12, label: state(12) });
  act(() => useFrameReview.getState().remove([1]));
  await act(async () => hook.respond(Response.json(status === 200
    ? { resultKey: 'result-11', version: 1, deleted: [{ index: 0, reason: 'FALSE_POSITIVE' }], staleCount: 0, applied: 1 }
    : { code: 'RESULT_CHANGED', message: 'changed' }, { status })));
  await waitFor(() => expect(hook.result.current.saving).toBe(false));
  expect(useFrameReview.getState().frameId).toBe(12);
  expect(useFrameReview.getState().resultKey).toBe('result-12');
  expect(useFrameReview.getState().baseVersion).toBe(0);
  expect([...useFrameReview.getState().pending.keys()]).toEqual([1]);
  expect(useFrameReview.getState().saved.size).toBe(0);
  expect(hook.client.getQueryData<State>(['catalog-frame-label', '/api/datasets/12/camera-frames/12'])?.review?.resultKey).toBe('result-12');
  expect(hook.client.getQueryData<State>(['catalog-frame-label', '/api/datasets/12/camera-frames/11'])?.review?.version).toBe(status === 200 ? 1 : 0);
  expect(leave).not.toHaveBeenCalled();
});

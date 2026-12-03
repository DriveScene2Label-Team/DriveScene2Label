import { create } from 'zustand';
import type { FrameReviewDto, ReviewChangeDto } from '@/features/labeling/CatalogFramePrediction';
import type { ReviewReason } from '@/features/labeling/reviewModel';

/**
 * Editing state of the camera-frame label review (spec v0.3 §7). Server state stays in TanStack Query; this holds the
 * saved deletions of the loaded review, unsaved changes, selection and per-frame undo/redo. Nothing is persisted.
 */
export interface Entry { deleted: boolean; reason?: ReviewReason }
interface Change { index: number; from: Entry; to: Entry }
type Action = Change[];

interface FrameReviewState {
  frameId: number | null;
  resultKey: string | null;
  baseVersion: number;
  /** Deletions stored on the server: index → reason. */
  saved: Map<number, ReviewReason | null>;
  /** Unsaved changes; an entry equal to the saved state is dropped (delete then restore = no change). */
  pending: Map<number, Entry>;
  selected: Set<number>;
  hideDeleted: boolean;
  /** Reason given to the next deletion (FR-08, default 오탐지). */
  reason: ReviewReason;
  undo: Action[];
  redo: Action[];
  load: (frameId: number | null, review: FrameReviewDto | null | undefined) => void;
  /** Takes a newer saved review and keeps only the pending changes that still differ from it (re-apply after a conflict). */
  rebase: (review: FrameReviewDto) => void;
  /** Saved successfully: the response becomes the saved state; pending and history are cleared. */
  markSaved: (review: FrameReviewDto) => void;
  select: (index: number, additive?: boolean) => void;
  setSelection: (indices: Iterable<number>) => void;
  clearSelection: () => void;
  /** Deletes the given (default: selected) boxes that are active. One undo step. */
  remove: (indices?: number[]) => number;
  /** Restores the given (default: selected) boxes that are deleted. One undo step. */
  restore: (indices?: number[]) => number;
  undoLast: () => void;
  redoLast: () => void;
  toggleHideDeleted: () => void;
  setReason: (reason: ReviewReason) => void;
}

const savedMap = (review: FrameReviewDto | null | undefined) =>
  new Map((review?.deleted ?? []).map(d => [d.index, d.reason ?? null] as const));

export function entryOf(state: Pick<FrameReviewState, 'saved' | 'pending'>, index: number): Entry {
  const pending = state.pending.get(index);
  if (pending) return pending;
  const reason = state.saved.get(index);
  return state.saved.has(index) ? { deleted: true, ...(reason ? { reason } : {}) } : { deleted: false };
}
export const isDeleted = (state: Pick<FrameReviewState, 'saved' | 'pending'>, index: number) => entryOf(state, index).deleted;
export const dirtyCount = (state: Pick<FrameReviewState, 'pending'>) => state.pending.size;
export function reviewChanges(state: Pick<FrameReviewState, 'pending'>): ReviewChangeDto[] {
  return [...state.pending].sort(([a], [b]) => a - b)
    .map(([index, e]) => e.deleted ? { index, deleted: true, ...(e.reason ? { reason: e.reason } : {}) } : { index, deleted: false });
}

function put(pending: Map<number, Entry>, saved: Map<number, ReviewReason | null>, index: number, entry: Entry) {
  if (entry.deleted === saved.has(index)) pending.delete(index);
  else pending.set(index, entry);
}

const empty = {
  frameId: null, resultKey: null, baseVersion: 0, saved: new Map(), pending: new Map(), selected: new Set<number>(),
  undo: [], redo: [],
} satisfies Partial<FrameReviewState>;

export const useFrameReview = create<FrameReviewState>()((set, get) => {
  function apply(action: Action, to: 'from' | 'to') {
    const { saved } = get();
    const pending = new Map(get().pending);
    for (const change of action) put(pending, saved, change.index, change[to]);
    return pending;
  }
  function change(indices: number[] | undefined, deleted: boolean) {
    const state = get();
    const targets = [...new Set(indices ?? [...state.selected])].filter(i => isDeleted(state, i) !== deleted);
    if (!targets.length) return 0;
    const action: Action = targets.map(index => ({
      index, from: entryOf(state, index), to: deleted ? { deleted: true, reason: state.reason } : { deleted: false },
    }));
    const selected = new Set(state.selected);
    if (deleted) targets.forEach(i => selected.delete(i));
    set({ pending: apply(action, 'to'), selected, undo: [...state.undo, action], redo: [] });
    return targets.length;
  }
  return {
    ...empty,
    hideDeleted: false,
    reason: 'FALSE_POSITIVE',
    load: (frameId, review) => set({
      ...empty, frameId, resultKey: review?.resultKey ?? null, baseVersion: review?.version ?? 0, saved: savedMap(review),
      pending: new Map(), selected: new Set(),
    }),
    rebase: review => {
      const saved = savedMap(review);
      const pending = new Map<number, Entry>();
      for (const [index, entry] of get().pending) put(pending, saved, index, entry);
      set({ saved, pending, resultKey: review.resultKey, baseVersion: review.version });
    },
    markSaved: review => set({
      saved: savedMap(review), pending: new Map(), resultKey: review.resultKey, baseVersion: review.version, undo: [], redo: [],
    }),
    select: (index, additive = false) => {
      const selected = new Set(additive ? get().selected : []);
      if (additive && selected.has(index)) selected.delete(index);
      else selected.add(index);
      set({ selected });
    },
    setSelection: indices => set({ selected: new Set(indices) }),
    clearSelection: () => { if (get().selected.size) set({ selected: new Set() }); },
    remove: indices => change(indices, true),
    restore: indices => change(indices, false),
    undoLast: () => {
      const { undo, redo } = get();
      const action = undo[undo.length - 1];
      if (action) set({ pending: apply(action, 'from'), undo: undo.slice(0, -1), redo: [...redo, action] });
    },
    redoLast: () => {
      const { undo, redo } = get();
      const action = redo[redo.length - 1];
      if (action) set({ pending: apply(action, 'to'), redo: redo.slice(0, -1), undo: [...undo, action] });
    },
    toggleHideDeleted: () => set({ hideDeleted: !get().hideDeleted }),
    setReason: reason => set({ reason }),
  };
});

import { create } from 'zustand';
import type { PaneId } from './workspace';

export interface RevisionDraft {
  jobId: number | null;
  version: number | null;
  deletedPredictionIds: number[];
  note: string;
}

interface LabelRevisionStore {
  panes: Record<PaneId, RevisionDraft>;
  stashed: Record<PaneId, Record<string, Pick<RevisionDraft, 'deletedPredictionIds' | 'note'>>>;
  select: (pane: PaneId, jobId: number, version: number) => void;
  deleteBox: (pane: PaneId, jobId: number, predictionId: number) => void;
  undoDelete: (pane: PaneId, jobId: number) => void;
  clearDraft: (pane: PaneId, jobId: number) => void;
  setNote: (pane: PaneId, jobId: number, note: string) => void;
}

const empty = (): RevisionDraft => ({ jobId: null, version: null, deletedPredictionIds: [], note: '' });
const draftKey = (jobId: number, version: number) => `${jobId}:${version}`;

export const useLabelRevision = create<LabelRevisionStore>()((set) => ({
  panes: { single: empty(), A: empty(), B: empty() },
  stashed: { single: {}, A: {}, B: {} },
  select: (pane, jobId, version) => set((s) => {
    const cur = s.panes[pane];
    if (cur.jobId === jobId && cur.version === version) return s;
    const drafts = { ...s.stashed[pane] };
    if (cur.jobId != null && cur.version != null && (cur.deletedPredictionIds.length || cur.note.trim())) {
      drafts[draftKey(cur.jobId, cur.version)] = { deletedPredictionIds: cur.deletedPredictionIds, note: cur.note };
    }
    const restored = drafts[draftKey(jobId, version)] ?? { deletedPredictionIds: [], note: '' };
    delete drafts[draftKey(jobId, version)];
    return {
      panes: { ...s.panes, [pane]: { jobId, version, deletedPredictionIds: restored.deletedPredictionIds, note: restored.note } },
      stashed: { ...s.stashed, [pane]: drafts },
    };
  }),
  deleteBox: (pane, jobId, predictionId) => set((s) => {
    const cur = s.panes[pane];
    if (cur.jobId !== jobId || cur.version == null || cur.deletedPredictionIds.includes(predictionId)) return s;
    return { panes: { ...s.panes, [pane]: { ...cur, deletedPredictionIds: [...cur.deletedPredictionIds, predictionId] } } };
  }),
  undoDelete: (pane, jobId) => set((s) => {
    const cur = s.panes[pane];
    if (cur.jobId !== jobId || cur.deletedPredictionIds.length === 0) return s;
    return { panes: { ...s.panes, [pane]: { ...cur, deletedPredictionIds: cur.deletedPredictionIds.slice(0, -1) } } };
  }),
  clearDraft: (pane, jobId) => set((s) => {
    const cur = s.panes[pane];
    if (cur.jobId !== jobId) return s;
    const drafts = { ...s.stashed[pane] };
    let hadStash = false;
    if (cur.version != null) delete drafts[draftKey(jobId, cur.version)];
    if (cur.version != null) hadStash = Object.hasOwn(s.stashed[pane], draftKey(jobId, cur.version));
    if (!cur.deletedPredictionIds.length && !cur.note && !hadStash) return s;
    return {
      panes: { ...s.panes, [pane]: { ...cur, deletedPredictionIds: [], note: '' } },
      stashed: { ...s.stashed, [pane]: drafts },
    };
  }),
  setNote: (pane, jobId, note) => set((s) => {
    const cur = s.panes[pane];
    if (cur.jobId !== jobId || cur.note === note) return s;
    return { panes: { ...s.panes, [pane]: { ...cur, note } } };
  }),
}));

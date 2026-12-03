import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { describeError, isApiError } from '@/api/http';
import { isDeleted, reviewChanges, useFrameReview } from '@/stores/frameReview';
import { toast, useToasts } from '@/stores/toast';
import { fetchFrameLabel, useSaveReview, type State } from './CatalogFramePrediction';
import { ReviewDialog, type ReviewPrompt } from './ReviewDialog';
import type { ReviewBox } from './reviewModel';

/**
 * Glue between the label query, the review store and the page (spec v0.3 FR-10 … FR-13, §8): keeps the store on the
 * loaded frame/result, saves, resolves conflicts, guards leaving and binds the keyboard shortcuts.
 */
export function useFrameReviewSession({ path, frameId, state, boxes, busy, playing }: {
  path: string | null; frameId: number | null; state: State | undefined; boxes: readonly ReviewBox[]; busy: boolean; playing: boolean;
}) {
  const client = useQueryClient();
  const save = useSaveReview();
  const dirty = useFrameReview(s => s.pending.size);
  const [prompt, setPrompt] = useState<ReviewPrompt | null>(null);
  const review = state?.review ?? null;
  const reviewable = !!review && state?.status === 'COMPLETED' && boxes.length > 0;
  const editable = reviewable && !busy && !playing && !save.isPending;
  const lockReason = !state?.result ? null
    : busy ? '라벨을 생성하는 동안에는 검수할 수 없어요. 생성이 끝나면 다시 검수할 수 있어요.'
      : playing ? '재생 중에는 검수할 수 없어요. 일시정지하면 다시 검수할 수 있어요.'
        : save.isPending ? '저장 중에는 검수할 수 없어요. 저장이 끝나면 다시 편집할 수 있어요.'
          : state.review === undefined ? '이 서버는 라벨 검수 저장을 지원하지 않아요.' : null;

  useEffect(() => {
    const store = useFrameReview.getState();
    if (!state) { if (store.frameId !== frameId) store.load(frameId, null); return; }
    const key = review?.resultKey ?? null;
    if (store.frameId !== frameId || store.resultKey !== key) {
      if (store.frameId === frameId && store.resultKey && key && store.pending.size)
        toast(`라벨이 새로 생성되어 저장하지 않은 변경 ${store.pending.size}건을 적용하지 못했어요`, 'error');
      store.load(frameId, review);
    } else if (review && review.version !== store.baseVersion && !store.pending.size) {
      store.load(frameId, review);
    }
  }, [frameId, state, review]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  function publish(fresh: State) {
    client.setQueriesData<State>({ queryKey: ['catalog-frame-label', path] }, old => old ? { ...old, ...fresh } : old);
  }

  function submit(then?: () => void, confirmedEmpty = false) {
    const store = useFrameReview.getState();
    if (!path || !store.resultKey || !store.pending.size || save.isPending ||
        store.frameId !== frameId || store.resultKey !== review?.resultKey) return;
    if (!confirmedEmpty && boxes.every(b => isDeleted(store, b.index))) { setPrompt({ kind: 'empty', then }); return; }
    const count = store.pending.size;
    const isCurrent = () => {
      const current = useFrameReview.getState();
      return current.frameId === store.frameId && current.resultKey === store.resultKey;
    };
    save.mutate({ path, body: { resultKey: store.resultKey, expectedVersion: store.baseVersion, changes: reviewChanges(store) } }, {
      onSuccess: saved => {
        if (!isCurrent()) return;
        useFrameReview.getState().markSaved(saved);
        setPrompt(null);
        toast(`라벨 변경 ${count}건 저장됨`, 'ok');
        then?.();
      },
      onError: error => {
        if (!isCurrent()) return;
        if (isApiError(error) && error.code === 'VERSION_CONFLICT') { setPrompt({ kind: 'conflict' }); return; }
        setPrompt(null);
        if (isApiError(error) && error.code === 'RESULT_CHANGED') {
          toast('라벨이 새로 생성되어 저장하지 않은 변경을 적용할 수 없어요. 새 결과를 불러와요', 'error');
          useFrameReview.getState().load(frameId, null);
          void client.invalidateQueries({ queryKey: ['catalog-frame-label', path] });
          return;
        }
        useToasts.getState().push(`저장 실패 — ${describeError(error)}`, 'error', { label: '다시 시도', run: () => submit(then, true) });
      },
    });
  }

  async function latest(): Promise<State | null> {
    if (!path) return null;
    try {
      const fresh = await fetchFrameLabel(path);
      return fresh;
    } catch (error) {
      toast(`최신 검수를 불러오지 못했어요 — ${describeError(error)}`, 'error');
      return null;
    }
  }

  async function reload() {
    const fresh = await latest();
    if (!fresh) return;
    useFrameReview.getState().load(frameId, fresh.review);
    publish(fresh);
    setPrompt(null);
  }

  async function reapply() {
    const fresh = await latest();
    if (!fresh) return;
    const store = useFrameReview.getState();
    if (!fresh.review || fresh.review.resultKey !== store.resultKey) {
      setPrompt(null);
      toast('라벨이 새로 생성되어 저장하지 않은 변경을 적용할 수 없어요. 새 결과를 불러와요', 'error');
      store.load(frameId, fresh.review);
      publish(fresh);
      return;
    }
    store.rebase(fresh.review);
    publish(fresh);
    setPrompt(null);
    if (!useFrameReview.getState().pending.size) toast('최신 검수와 내 변경이 같아 저장할 변경이 없어요', 'info');
    else submit();
  }

  /** Runs `leave` now, or after the user saves/discards unsaved changes (FR-12). */
  function guard(leave: () => void) {
    if (save.isPending) { toast('저장이 끝난 뒤 이동해 주세요.', 'info'); return; }
    if (useFrameReview.getState().pending.size) setPrompt({ kind: 'leave', then: leave });
    else leave();
  }

  const onKey = useRef<(e: KeyboardEvent) => void>(() => {});
  onKey.current = (e: KeyboardEvent) => {
    if (!reviewable || prompt || e.defaultPrevented) return;
    const target = e.target instanceof Element ? e.target : null;
    if (target?.closest('input,textarea,select,[contenteditable="true"],[role="dialog"],[role="alertdialog"],[role="menu"]')) return;
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();
    const store = useFrameReview.getState();
    if (mod && key === 's') { e.preventDefault(); if (editable) submit(); return; }
    if (!mod && !e.altKey && e.key === 'Escape') { store.clearSelection(); return; }
    if (!mod && !e.altKey && key === 'h') { store.toggleHideDeleted(); return; }
    if (!editable) return;
    if (mod && key === 'z') { e.preventDefault(); if (e.shiftKey) store.redoLast(); else store.undoLast(); return; }
    if (mod && key === 'y') { e.preventDefault(); store.redoLast(); return; }
    if (mod && key === 'a') { e.preventDefault(); store.setSelection(boxes.filter(b => !isDeleted(store, b.index)).map(b => b.index)); return; }
    if (!mod && !e.altKey && (e.key === 'Delete' || e.key === 'Backspace') && store.selected.size) {
      e.preventDefault();
      if (!store.remove()) store.restore();
    }
  };
  useEffect(() => {
    const listener = (e: KeyboardEvent) => onKey.current(e);
    window.addEventListener('keydown', listener);
    return () => window.removeEventListener('keydown', listener);
  }, []);

  const dialog = prompt && <ReviewDialog prompt={prompt} dirty={dirty} saving={save.isPending} onClose={() => setPrompt(null)}
    onSaveAndLeave={() => { if (prompt.kind === 'leave') submit(prompt.then); }}
    onDiscardAndLeave={() => {
      if (save.isPending || prompt.kind !== 'leave') return;
      useFrameReview.getState().load(frameId, review);
      setPrompt(null);
      prompt.then();
    }}
    onReload={() => void reload()} onReapply={() => void reapply()}
    onConfirmEmpty={() => { if (prompt.kind === 'empty') { setPrompt(null); submit(prompt.then, true); } }}/>;

  return { reviewable, editable, dirty, saving: save.isPending, lockReason, submit, guard, dialog };
}

/** Toolbar save control (FR-11): “저장 안 됨 N건” plus the save button, disabled without changes. */
export function ReviewSaveButton({ dirty, saving, editable, onSave }: { dirty: number; saving: boolean; editable: boolean; onSave: () => void }) {
  return <div className="review-save" role="group" aria-label="라벨 검수 저장">
    {dirty > 0 && <span className="review-dirty" role="status">저장 안 됨 {dirty}건</span>}
    <button type="button" className="btn sm primary" disabled={!dirty || saving || !editable} onClick={onSave}
      title="검수 변경 저장 (Ctrl+S)">{saving ? '저장 중…' : '저장'}</button>
  </div>;
}

import { beforeEach, describe, expect, it } from 'vitest';
import { dirtyCount, isDeleted, reviewChanges, useFrameReview } from './frameReview';

const review = (version: number, deleted: Array<[number, string]> = []) =>
  ({ resultKey: 'key', version, staleCount: 0, deleted: deleted.map(([index, reason]) => ({ index, reason: reason as 'DUPLICATE' })) });
const s = () => useFrameReview.getState();

describe('frame review store', () => {
  beforeEach(() => { s().load(7, review(2, [[3, 'DUPLICATE']])); s().setReason('FALSE_POSITIVE'); });

  it('loads saved deletions and starts clean', () => {
    expect(s().frameId).toBe(7);
    expect(s().baseVersion).toBe(2);
    expect(isDeleted(s(), 3)).toBe(true);
    expect(isDeleted(s(), 0)).toBe(false);
    expect(dirtyCount(s())).toBe(0);
  });

  it('selects, adds with a modifier and toggles off', () => {
    s().select(1);
    s().select(2, true);
    expect([...s().selected]).toEqual([1, 2]);
    s().select(1, true);
    expect([...s().selected]).toEqual([2]);
    s().select(0);
    expect([...s().selected]).toEqual([0]);
  });

  it('deletes the selection with the chosen reason and restoring a pending deletion leaves no change', () => {
    s().setSelection([0, 1, 3]);
    s().setReason('WRONG_CLASS');
    expect(s().remove()).toBe(2);
    expect(s().selected.size).toBe(1);
    expect(reviewChanges(s())).toEqual([{ index: 0, deleted: true, reason: 'WRONG_CLASS' }, { index: 1, deleted: true, reason: 'WRONG_CLASS' }]);
    s().restore([0]);
    expect(reviewChanges(s())).toEqual([{ index: 1, deleted: true, reason: 'WRONG_CLASS' }]);
  });

  it('restores a saved deletion as an unsaved change', () => {
    expect(s().restore([3])).toBe(1);
    expect(reviewChanges(s())).toEqual([{ index: 3, deleted: false }]);
    s().remove([3]);
    expect(dirtyCount(s())).toBe(0);
  });

  it('undoes a multi-box deletion in one step and redoes it', () => {
    s().setSelection([0, 1, 2]);
    s().remove();
    expect(dirtyCount(s())).toBe(3);
    s().undoLast();
    expect(dirtyCount(s())).toBe(0);
    s().redoLast();
    expect(dirtyCount(s())).toBe(3);
    s().undoLast();
    s().restore([3]);
    expect(s().redo).toHaveLength(0);
  });

  it('rebases pending changes on a newer review and drops those already saved', () => {
    s().remove([0]);
    s().remove([1]);
    s().rebase(review(4, [[0, 'FALSE_POSITIVE']]));
    expect(s().baseVersion).toBe(4);
    expect(reviewChanges(s())).toEqual([{ index: 1, deleted: true, reason: 'FALSE_POSITIVE' }]);
    expect(isDeleted(s(), 3)).toBe(false);
  });

  it('clears pending changes and history after saving', () => {
    s().remove([0]);
    s().markSaved(review(3, [[0, 'FALSE_POSITIVE'], [3, 'DUPLICATE']]));
    expect(dirtyCount(s())).toBe(0);
    expect(s().undo).toHaveLength(0);
    expect(s().baseVersion).toBe(3);
    expect(isDeleted(s(), 0)).toBe(true);
  });
});

import { useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react';
import { entryOf, useFrameReview } from '@/stores/frameReview';
import { byDistance, formatDistance, pickBox, type Pt, type ReviewBox } from './reviewModel';

const cuboidEdges = [[0,1],[2,3],[4,5],[6,7],[0,2],[1,3],[4,6],[5,7],[0,4],[1,5],[2,6],[3,7]] as const;
const SCREEN_TOLERANCE = 4;
const additive = (e: { shiftKey: boolean; ctrlKey: boolean; metaKey: boolean }) => e.shiftKey || e.ctrlKey || e.metaKey;

/** Boxes drawn on the camera image: hidden deleted boxes are skipped. */
export function useVisibleBoxes(boxes: readonly ReviewBox[]) {
  const saved = useFrameReview(s => s.saved);
  const pending = useFrameReview(s => s.pending);
  const hideDeleted = useFrameReview(s => s.hideDeleted);
  return hideDeleted ? boxes.filter(b => !entryOf({ saved, pending }, b.index).deleted) : boxes;
}

/**
 * Predicted cuboids inside the camera SVG (viewBox = image pixels). Drawn far → near so the nearest box is on top.
 * Each box is a keyboard-focusable button; mouse picking is done on the SVG by {@link useStagePick}.
 */
export function PredictionLayer({ boxes, showClass, fontSize, editable }: {
  boxes: readonly ReviewBox[]; showClass: boolean; fontSize: number; editable: boolean;
}) {
  const saved = useFrameReview(s => s.saved);
  const pending = useFrameReview(s => s.pending);
  const selected = useFrameReview(s => s.selected);
  const select = useFrameReview(s => s.select);
  const drawn = [...boxes].sort((a, b) => byDistance(b, a));
  return <g className="pred-layer">
    {drawn.map(box => {
      const entry = entryOf({ saved, pending }, box.index);
      const on = selected.has(box.index);
      const unsaved = pending.has(box.index);
      const state = entry.deleted ? '삭제됨' : '';
      return <g key={box.index} data-review-index={box.index}
        className={'pred-box' + (on ? ' is-selected' : '') + (entry.deleted ? ' is-deleted' : '') + (unsaved ? ' is-unsaved' : '')}
        role="button" tabIndex={editable ? 0 : -1} aria-pressed={on} aria-disabled={!editable || undefined}
        aria-label={`예측 ${box.name} · ${formatDistance(box.distance)}${state ? ' · ' + state : ''}${unsaved ? ' · 저장 안 됨' : ''}`}
        onKeyDown={(e: KeyboardEvent) => {
          if (!editable || (e.key !== 'Enter' && e.key !== ' ')) return;
          e.preventDefault();
          select(box.index, additive(e));
        }}>
        <title>{box.name} · {formatDistance(box.distance)}{state && ' · ' + state}</title>
        <polygon className="pred-hit" points={box.hull.map(p => p.join(',')).join(' ')}/>
        <path className="pred-edges" vectorEffect="non-scaling-stroke"
          d={cuboidEdges.map(([a, b]) => 'M' + box.corners[a]!.join(',') + 'L' + box.corners[b]!.join(',')).join(' ')}/>
        {showClass && <text x={box.box[0] + 2} y={Math.max(16, box.box[1] - 3)} fontSize={fontSize}>
          {box.name}{entry.deleted ? ' (삭제됨)' : ''}</text>}
      </g>;
    })}
  </g>;
}

function toSvgPoint(svg: SVGSVGElement, x: number, y: number): { point: Pt; scale: number } | null {
  const matrix = typeof svg.getScreenCTM === 'function' ? svg.getScreenCTM() : null;
  if (!matrix || typeof DOMPoint === 'undefined') return null;
  const p = new DOMPoint(x, y).matrixTransform(matrix.inverse());
  return { point: [p.x, p.y], scale: Math.hypot(matrix.a, matrix.b) || 1 };
}
const targetIndex = (target: EventTarget | null) => {
  const el = target instanceof Element ? target.closest('[data-review-index]') : null;
  return el ? Number(el.getAttribute('data-review-index')) : null;
};

export interface ContextMenuState { x: number; y: number }

/**
 * SVG click/context-menu handlers (§6.1): the nearest hull under the pointer wins, clicking the same spot (±4 px)
 * again cycles to the box behind, an empty spot clears the selection. Clicks without coordinates (keyboard or
 * assistive technology) use the clicked box element.
 */
export function useStagePick(boxes: readonly ReviewBox[], editable: boolean) {
  const last = useRef<{ point: Pt; index: number } | null>(null);
  const [menu, setMenu] = useState<ContextMenuState | null>(null);
  const identity = boxes.map(b => b.index).join(',');
  useEffect(() => { last.current = null; setMenu(null); }, [identity, editable]);
  function pick(e: MouseEvent<SVGSVGElement>, cycle: boolean): number | null {
    const at = e.detail === 0 ? null : toSvgPoint(e.currentTarget, e.clientX, e.clientY);
    if (!at) return targetIndex(e.target);
    const tolerance = SCREEN_TOLERANCE / at.scale;
    const hit = pickBox(boxes, at.point, tolerance, cycle ? last.current : null);
    last.current = hit ? { point: at.point, index: hit.index } : null;
    return hit?.index ?? null;
  }
  return {
    menu,
    closeMenu: () => setMenu(null),
    onClick: (e: MouseEvent<SVGSVGElement>) => {
      setMenu(null);
      if (!editable) return;
      const index = pick(e, true);
      const review = useFrameReview.getState();
      if (index == null) { if (!additive(e)) review.clearSelection(); return; }
      review.select(index, additive(e));
    },
    onContextMenu: (e: MouseEvent<SVGSVGElement>) => {
      if (!editable) return;
      const index = pick(e, false);
      if (index == null) { setMenu(null); return; }
      e.preventDefault();
      const review = useFrameReview.getState();
      if (!review.selected.has(index)) review.select(index, false);
      const host = e.currentTarget.parentElement?.getBoundingClientRect();
      setMenu({ x: e.clientX - (host?.left ?? 0), y: e.clientY - (host?.top ?? 0) });
    },
  };
}

/** Right-click menu for the selected boxes (FR-07, FR-09). */
export function BoxContextMenu({ menu, onClose, onShowList }: { menu: ContextMenuState; onClose: () => void; onShowList: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const state = useFrameReview();
  const selected = [...state.selected];
  const deleted = selected.filter(i => entryOf(state, i).deleted);
  const active = selected.length - deleted.length;
  useEffect(() => {
    ref.current?.querySelector<HTMLButtonElement>('button')?.focus();
    const close = (e: Event) => { if (!(e.target instanceof Node && ref.current?.contains(e.target))) onClose(); };
    const key = (e: globalThis.KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); onClose(); } };
    window.addEventListener('pointerdown', close, true);
    window.addEventListener('keydown', key, true);
    return () => { window.removeEventListener('pointerdown', close, true); window.removeEventListener('keydown', key, true); };
  }, [onClose]);
  const run = (fn: () => void) => () => { fn(); onClose(); };
  return <div ref={ref} className="menu review-menu" role="menu" aria-label="예측 박스 메뉴" style={{ left: menu.x, top: menu.y }}>
    {active > 0 && <button type="button" role="menuitem" onClick={run(() => state.remove())}>
      삭제{active > 1 ? ` (${active}개)` : ''}<span className="menu-key">Delete</span></button>}
    {deleted.length > 0 && <button type="button" role="menuitem" onClick={run(() => state.restore(deleted))}>
      복원{deleted.length > 1 ? ` (${deleted.length}개)` : ''}</button>}
    <button type="button" role="menuitem" onClick={run(onShowList)}>‘객체’ 탭에서 보기</button>
  </div>;
}

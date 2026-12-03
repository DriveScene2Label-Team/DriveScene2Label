import { useEffect, useRef, useState } from 'react';
import { entryOf, useFrameReview } from '@/stores/frameReview';
import { byDistance, formatDistance, REVIEW_REASONS, reasonLabel, type ReviewBox, type ReviewReason } from './reviewModel';
import type { State } from './CatalogFramePrediction';

type Sort = 'distance' | 'class';

/** ‘객체’ tab of the camera-frame review (FR-06 … FR-09, FR-13, FR-14). */
export function ReviewObjectList({ boxes, state, path, editable, lockReason }: {
  boxes: readonly ReviewBox[]; state: State; path: string; editable: boolean; lockReason: string | null;
}) {
  const [sort, setSort] = useState<Sort>('distance');
  const list = useRef<HTMLUListElement>(null);
  const review = useFrameReview();
  const result = state.result!;
  const rows = [...boxes].sort(sort === 'distance' ? byDistance : (a, b) => a.name.localeCompare(b.name) || byDistance(a, b));
  const deletedCount = boxes.filter(b => entryOf(review, b.index).deleted).length;
  const lastSelected = [...review.selected].at(-1);
  useEffect(() => {
    if (lastSelected == null) return;
    list.current?.querySelector<HTMLElement>(`[data-review-row="${lastSelected}"]`)?.scrollIntoView?.({ block: 'nearest' });
  }, [lastSelected]);
  const saved = state.review;
  function downloadOriginal() {
    const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' }));
    const a = Object.assign(document.createElement('a'), { href: url, download: `frame-${state.frameId ?? 'label'}-original.json` });
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
  return <section className="group review-list" aria-label="예측 객체 검수">
    <div className="review-head">
      <h3 className="group-title">객체 {boxes.length - deletedCount} / {boxes.length}</h3>
      <select className="popup popup--sm" aria-label="정렬" value={sort} onChange={e => setSort(e.currentTarget.value as Sort)}>
        <option value="distance">정렬: 거리 ↑</option>
        <option value="class">정렬: 클래스</option>
      </select>
    </div>
    {lockReason && <p className="notice" role="status">{lockReason}</p>}
    {!!saved?.staleCount && <p className="notice" role="status">라벨이 새로 생성되어 이전 검수 {saved.staleCount}건이 적용되지 않았어요.</p>}
    {result.isKeyframe === false ? <p>이 프레임은 씬 추론의 키프레임이 아니라 검수할 박스가 없어요.</p>
      : !boxes.length ? <p>화면에 표시할 3D 예측 박스가 없어요.</p> : <>
      <label className="review-reason">삭제 사유
        <select className="popup popup--sm" value={review.reason} disabled={!editable}
          onChange={e => review.setReason(e.currentTarget.value as ReviewReason)}>
          {REVIEW_REASONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <ul ref={list} className="review-rows" aria-label="현재 프레임의 예측 객체">
        {rows.map(box => {
          const entry = entryOf(review, box.index);
          const on = review.selected.has(box.index);
          const unsaved = review.pending.has(box.index);
          const status = entry.deleted ? `삭제됨 · ${reasonLabel(entry.reason)}` : unsaved ? '복원됨' : '활성';
          return <li key={box.index} data-review-row={box.index}
            className={'review-row' + (on ? ' is-sel' : '') + (entry.deleted ? ' is-deleted' : '')}>
            <button type="button" className="review-row-main" aria-pressed={on} disabled={!editable}
              onClick={e => review.select(box.index, e.shiftKey || e.ctrlKey || e.metaKey)}>
              <span className="c-cls">{box.name}</span>
              <span className="c-sub">{formatDistance(box.distance)} · {status}{unsaved ? ' · 저장 안 됨' : ''}</span>
            </button>
            <button type="button" className={'btn sm ' + (entry.deleted ? 'plain' : 'danger-text')} disabled={!editable}
              aria-label={`${box.name} ${formatDistance(box.distance)} ${entry.deleted ? '복원' : '삭제'}`}
              onClick={() => entry.deleted ? review.restore([box.index]) : review.remove([box.index])}>
              {entry.deleted ? '복원' : '삭제'}</button>
          </li>;
        })}
      </ul>
      <p className="obj-foot review-foot" role="status">
        활성 {boxes.length - deletedCount} · 삭제 {deletedCount} · 선택 {review.selected.size}{saved ? ` · v${saved.version}` : ''}
      </p>
      <p className="review-hint">클릭으로 선택, Shift·⌘/Ctrl+클릭으로 추가 선택, Delete로 삭제, Ctrl+Z로 되돌리기, Ctrl+S로 저장해요.
        같은 자리를 다시 클릭하면 뒤에 겹친 박스가 선택돼요.</p>
    </>}
    {saved && <div className="review-downloads">
      <a className="link" href={path + '/label/reviewed'} download>검수 결과 JSON 받기 (저장된 v{saved.version})</a>
      <button type="button" className="link" onClick={downloadOriginal}>원래 자동 라벨 JSON 받기</button>
    </div>}
  </section>;
}

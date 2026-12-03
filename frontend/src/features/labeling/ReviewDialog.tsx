import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';

/** Prompts of the camera-frame review: leaving with unsaved changes (FR-12), version conflict (§8), deleting every box (§8). */
export type ReviewPrompt =
  | { kind: 'leave'; then: () => void }
  | { kind: 'conflict' }
  | { kind: 'empty'; then?: () => void };

export function ReviewDialog({ prompt, dirty, saving, onClose, onSaveAndLeave, onDiscardAndLeave, onReload, onReapply, onConfirmEmpty }: {
  prompt: ReviewPrompt; dirty: number; saving: boolean; onClose: () => void;
  onSaveAndLeave: () => void; onDiscardAndLeave: () => void; onReload: () => void; onReapply: () => void; onConfirmEmpty: () => void;
}) {
  const content = prompt.kind === 'leave' ? {
    title: `저장하지 않은 변경 ${dirty}건이 있어요`,
    body: '이 프레임을 떠나기 전에 검수 변경을 저장할까요? 저장하지 않으면 변경이 사라져요.',
    actions: <>
      <button type="button" className="btn" id="review-dlg-cancel" disabled={saving} onClick={onClose}>취소</button>
      <button type="button" className="btn" disabled={saving} onClick={onDiscardAndLeave}>저장 안 함</button>
      <button type="button" className="btn primary" disabled={saving} onClick={onSaveAndLeave}>{saving ? '저장 중…' : '저장'}</button>
    </>,
  } : prompt.kind === 'conflict' ? {
    title: '다른 곳에서 먼저 저장했어요',
    body: `이 프레임의 검수가 다른 탭이나 사용자에 의해 바뀌었어요. 최신 검수를 불러오면 내 변경 ${dirty}건은 버려져요. 내 변경을 다시 적용하면 최신 검수 위에 얹어 다시 저장해요(이미 같은 상태인 항목은 빠져요).`,
    actions: <>
      <button type="button" className="btn" id="review-dlg-cancel" onClick={onClose}>취소</button>
      <button type="button" className="btn" disabled={saving} onClick={onReload}>최신 불러오기</button>
      <button type="button" className="btn primary" disabled={saving} onClick={onReapply}>내 변경 다시 적용</button>
    </>,
  } : {
    title: '이 프레임의 라벨이 0개가 돼요',
    body: '모든 예측 박스를 삭제한 상태로 저장해요. 저장한 뒤에도 복원할 수 있어요.',
    actions: <>
      <button type="button" className="btn" id="review-dlg-cancel" onClick={onClose}>취소</button>
      <button type="button" className="btn danger" disabled={saving} onClick={onConfirmEmpty}>저장</button>
    </>,
  };
  return <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }}>
    <DialogContent className="alert review-dialog" role="alertdialog" aria-describedby="review-dlg-d"
      onOpenAutoFocus={e => { e.preventDefault(); document.getElementById('review-dlg-cancel')?.focus(); }}>
      <DialogTitle className="alert-title">{content.title}</DialogTitle>
      <DialogDescription className="alert-msg" id="review-dlg-d">{content.body}</DialogDescription>
      <div className="alert-btns">{content.actions}</div>
    </DialogContent>
  </Dialog>;
}

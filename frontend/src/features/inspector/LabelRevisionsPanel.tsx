import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { Scene } from '@/api/models';
import { describeError, downloadBlob } from '@/api/http';
import { jobStatusQuery, labelRevisionQuery, labelRevisionsQuery, qk, recordingsQuery, saveLabelRevision } from '@/api/queries';
import { formatKstMinute } from '@/lib/time/formatKst';
import { toast } from '@/stores/toast';
import { useLabelRevision } from '@/stores/labelRevision';
import { useWorkspace, type PaneId } from '@/stores/workspace';

const REVISION_EXPORT = 'ds2l-rrd-v4';

export function LabelRevisionsPanel({ paneId, scene, jobId }: { paneId: PaneId; scene: Scene; jobId: number }) {
  const qc = useQueryClient();
  const pane = useWorkspace((s) => s.panes[paneId]);
  const draft = useLabelRevision((s) => s.panes[paneId]);
  const select = useLabelRevision((s) => s.select);
  const stageDelete = useLabelRevision((s) => s.deleteBox);
  const undoDelete = useLabelRevision((s) => s.undoDelete);
  const clearDraft = useLabelRevision((s) => s.clearDraft);
  const setNote = useLabelRevision((s) => s.setNote);
  const status = useQuery({ ...jobStatusQuery(jobId), enabled: jobId > 0, staleTime: 30_000 });
  const revisions = useQuery({ ...labelRevisionsQuery(jobId), enabled: status.data?.status === 'COMPLETED' });
  const recordings = useQuery({ ...recordingsQuery(scene.id), enabled: status.data?.status === 'COMPLETED' });
  const revisionVersion = draft.jobId === jobId ? draft.version : null;
  const currentVersion = revisionVersion ?? revisions.data?.latestVersion ?? 0;
  const revision = useQuery({ ...labelRevisionQuery(jobId, currentVersion), enabled: status.data?.status === 'COMPLETED' && revisionVersion != null });
  const [saving, setSaving] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const versionedRecordingReady = !!recordings.data?.some((r) => r.jobId === jobId && r.status === 'READY' && r.exportVersion === REVISION_EXPORT);

  useEffect(() => {
    if (!revisions.data) return;
    if (draft.jobId !== jobId || draft.version == null) select(paneId, jobId, revisions.data.latestVersion);
  }, [revisions.data, draft.jobId, draft.version, jobId, paneId, select]);

  const selectedBox = useMemo(() => {
    const m = pane.selectedBoxKey?.match(/^pred:(\d+):(\d+)$/);
    if (!m || Number(m[1]) !== jobId) return null;
    const id = Number(m[2]);
    const currentSample = pane.displayedSampleToken;
    if (!revision.data || !currentSample) return null;
    return revision.data.boxesBySample.get(currentSample)?.find((box) => box.id === id) ?? null;
  }, [pane.selectedBoxKey, pane.displayedSampleToken, jobId, revision.data]);

  if (status.data?.status !== 'COMPLETED') return null;
  if (revisions.isError) return <section className="group revision-panel" data-testid="label-revisions"><h3 className="group-title">수정본</h3><p className="muted">버전 목록을 불러오지 못했어요 · {describeError(revisions.error)}</p><button className="btn sm weak" onClick={() => void revisions.refetch()}>다시 불러오기</button></section>;
  if (!revisions.data || revisionVersion == null) return <section className="group revision-panel" data-testid="label-revisions"><h3 className="group-title">수정본</h3><p className="muted">라벨 버전을 확인하고 있어요…</p></section>;

  const selectedIds = new Set(revision.data ? [...revision.data.boxesBySample.values()].flat().map((b) => b.id) : []);
  const validDraftIds = draft.deletedPredictionIds.filter((id) => selectedIds.has(id));
  const dirty = validDraftIds.length > 0 || draft.note.trim().length > 0;

  const removeSelected = () => {
    if (!versionedRecordingReady) { toast('박스별 버전 검수를 위해 3D recording을 업데이트해 주세요', 'error'); return; }
    if (!selectedBox || validDraftIds.includes(selectedBox.id)) return;
    stageDelete(paneId, jobId, selectedBox.id);
    toast(`현재 프레임에서 예측 박스 ${selectedBox.id}를 지웠어요 · 저장 전`);
  };

  const save = async () => {
    if (!versionedRecordingReady || !revision.data || !dirty || saving) return;
    setSaving(true);
    try {
      const saved = await saveLabelRevision(jobId, {
        baseVersion: revisionVersion,
        expectedLatestVersion: revisions.data.latestVersion,
        deletedPredictionIds: validDraftIds,
        note: draft.note.trim() || null,
      });
      await qc.invalidateQueries({ queryKey: qk.labelRevisions(jobId) });
      qc.setQueryData(qk.labelRevision(jobId, saved.revision.version), undefined);
      clearDraft(paneId, jobId);
      select(paneId, jobId, saved.revision.version);
      toast(`v${saved.revision.version} 수정본을 저장했어요`);
    } catch (err) {
      if (typeof err === 'object' && err && 'status' in err && err.status === 409) {
        await qc.invalidateQueries({ queryKey: qk.labelRevisions(jobId) });
        const latest = qc.getQueryData(qk.labelRevisions(jobId)) as { latestVersion: number } | undefined;
        if (latest) select(paneId, jobId, latest.latestVersion);
        toast(`다른 사용자가 먼저 저장했어요. v${latest?.latestVersion ?? '최신'}을 열었고, 저장 전 변경은 기존 버전에 보관했어요.`, 'error');
      } else toast(`수정본을 저장하지 못했어요 · ${describeError(err)}`, 'error');
    } finally { setSaving(false); }
  };

  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    try {
      const result = await downloadBlob(`/api/auto-label/jobs/${jobId}/revisions/${revisionVersion}/download`);
      const url = URL.createObjectURL(result.blob);
      const a = document.createElement('a'); a.href = url; a.download = result.filename ?? `${scene.name}-job-${jobId}-v${revisionVersion}-labels.json`;
      document.body.append(a); a.click(); a.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (err) { toast(`JSON을 내려받지 못했어요 · ${describeError(err)}`, 'error'); }
    finally { setDownloading(false); }
  };

  const labels = revisions.data.revisions.map((r) => r.version === 0
    ? 'v0 · VESPA 원본'
    : `v${r.version} · ${formatKstMinute(r.createdAt)}${r.note ? ` · ${r.note}` : ''}`);

  return (
    <section className="group revision-panel" data-testid="label-revisions" aria-labelledby={`revision-heading-${paneId}`}>
      <div className="revision-head"><h3 className="group-title" id={`revision-heading-${paneId}`}>검수 버전</h3><span className="muted small">작업 #{jobId}</span></div>
      {!versionedRecordingReady && (
        <p className="revision-notice" role="status">버전별 3D 표시를 위해 새 3D recording(ds2l-rrd-v4)이 필요해요. 기존 recording과 라벨 데이터는 보존돼요.</p>
      )}
      <label className="revision-label" htmlFor={`revision-select-${paneId}`}>표시할 버전</label>
      <select id={`revision-select-${paneId}`} className="popup" value={revisionVersion} disabled={revisions.isFetching || revision.isPending || !versionedRecordingReady}
        onChange={(e) => select(paneId, jobId, Number(e.currentTarget.value))} data-testid="revision-select">
        {revisions.data.revisions.map((r, i) => <option key={r.version} value={r.version}>{labels[i]}</option>)}
      </select>
      {revision.isError && <div className="revision-error" role="alert">수정본을 불러오지 못했어요 · {describeError(revision.error)} <button className="link" onClick={() => void revision.refetch()}>다시 시도</button></div>}
      {revision.data && (
        <>
          <p className="muted small">{revision.data.boxCount.toLocaleString('ko-KR')}개 박스 · {revision.data.sampleTokens.size}프레임 · 저장 {formatKstMinute(revision.data.revision.createdAt)} (KST)</p>
          <div className="revision-actions">
            <button type="button" className="btn sm destructive" disabled={!selectedBox || !versionedRecordingReady || validDraftIds.includes(selectedBox.id)} onClick={removeSelected} data-testid="stage-delete-prediction">선택 박스 삭제</button>
            <button type="button" className="btn sm weak" disabled={!validDraftIds.length} onClick={() => undoDelete(paneId, jobId)}>삭제 되돌리기</button>
          </div>
          {!selectedBox && <p className="muted small">현재 프레임의 예측 박스를 3D 화면에서 선택하면 삭제할 수 있어요.</p>}
          {!!validDraftIds.length && <p className="revision-dirty" role="status">저장하지 않은 변경 {validDraftIds.length}개 · 박스 ID {validDraftIds.join(', ')}</p>}
          <label className="revision-label" htmlFor={`revision-note-${paneId}`}>수정 메모 (선택)</label>
          <textarea id={`revision-note-${paneId}`} className="field revision-note" maxLength={500} value={draft.note} placeholder="예: 오검출 박스 삭제" onChange={(e) => setNote(paneId, jobId, e.currentTarget.value)} />
          <div className="revision-actions">
            <button type="button" className="btn primary sm" disabled={!dirty || saving || !versionedRecordingReady} onClick={() => void save()} data-testid="save-label-revision">
              {saving ? '저장 중…' : '수정본 저장'}
            </button>
            <button type="button" className="btn sm weak" disabled={!dirty || saving} onClick={() => clearDraft(paneId, jobId)}>저장 전 변경 취소</button>
            <button type="button" className="btn sm" disabled={downloading || revision.isPending} onClick={() => void download()} data-testid="download-label-revision">
              {downloading ? '준비 중…' : '선택 버전 다운로드'}
            </button>
          </div>
          {!!revision.data.changes.length && <details className="disclosure revision-history"><summary>이 버전의 삭제 이력 {revision.data.changes.length}개</summary><ul>{revision.data.changes.map((c) => <li key={c.predictionId}>{c.sampleToken} · 예측 박스 {c.predictionId} 삭제</li>)}</ul></details>}
          <p className="muted small">버전을 바꾸거나 삭제를 준비하면 3D 화면도 자동으로 맞춰져요.</p>
        </>
      )}
    </section>
  );
}

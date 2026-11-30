import { useEffect, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { BoxView, JobResults, SampleRef } from '@/api/models';
import { jobResultsQuery, jobStatusQuery, labelRevisionQuery, labelRevisionsQuery, recordingsQuery } from '@/api/queries';
import { useLabelRevision } from '@/stores/labelRevision';
import type { PaneId } from '@/stores/workspace';

export type PredState =
  | { kind: 'none' }
  | { kind: 'loading'; jobId: number }
  | { kind: 'error'; jobId: number; error: unknown; refetch: () => void }
  /** The shown job has no entry for this sample (other scene or dataset): nothing is drawn. */
  | { kind: 'not-in-job'; jobId: number }
  | { kind: 'ready'; jobId: number; boxes: BoxView[] };

/** Predictions of the shown completed job for one sample, matched by datasetId + sampleToken. */
export function predictionsFor(results: JobResults, sample: SampleRef): BoxView[] | null {
  if (results.datasetId !== sample.datasetId || !results.sampleTokens.has(sample.token)) return null;
  return results.boxesBySample.get(sample.token) ?? [];
}

export function usePredictions(resultJobId: number | null, sample: SampleRef | null, paneId: PaneId = 'single', sceneId: number | null = null): PredState {
  const revision = useLabelRevision((s) => s.panes[paneId]);
  const revisions = useQuery({ ...labelRevisionsQuery(resultJobId ?? -1), enabled: resultJobId != null });
  const recordings = useQuery({ ...recordingsQuery(sceneId ?? -1), enabled: resultJobId != null && sceneId != null });
  const versionedRecordingReady = recordings.data?.some((recording) => recording.jobId === resultJobId && recording.status === 'READY' && recording.exportVersion === 'ds2l-rrd-v4') ?? false;
  const selectedVersion = revision.jobId === resultJobId ? revision.version : null;
  const targetVersion = selectedVersion ?? revisions.data?.latestVersion ?? null;
  const useVersion = resultJobId != null && targetVersion != null && versionedRecordingReady;
  const base = useQuery({ ...jobResultsQuery(resultJobId ?? -1), enabled: resultJobId != null && !useVersion });
  const versioned = useQuery({ ...labelRevisionQuery(resultJobId ?? -1, targetVersion ?? 0), enabled: useVersion });
  const q = useVersion ? versioned : base;
  useEffect(() => {
    if (resultJobId != null && revisions.data && (revision.jobId !== resultJobId || revision.version == null)) {
      useLabelRevision.getState().select(paneId, resultJobId, revisions.data.latestVersion);
    }
  }, [resultJobId, revisions.data, revision.jobId, revision.version, paneId]);
  if (resultJobId == null) return { kind: 'none' };
  if (q.isPending) return { kind: 'loading', jobId: resultJobId };
  if (q.isError) return { kind: 'error', jobId: resultJobId, error: q.error, refetch: () => void q.refetch() };
  if (!sample) return { kind: 'loading', jobId: resultJobId };
  const hidden = revision.jobId === resultJobId ? new Set(revision.deletedPredictionIds) : new Set<number>();
  const selected = predictionsFor(q.data, sample);
  const boxes = selected?.filter((box) => !hidden.has(box.id)) ?? null;
  return boxes ? { kind: 'ready', jobId: resultJobId, boxes } : { kind: 'not-in-job', jobId: resultJobId };
}

/**
 * Boxes of the comparison job for one sample, marked `compare` so the cameras draw them in their own colour.
 * The same job as the shown result is not compared with itself.
 */
export function useComparePredictions(compareJobId: number | null, resultJobId: number | null, sample: SampleRef | null): BoxView[] {
  const id = compareJobId != null && compareJobId !== resultJobId ? compareJobId : null;
  const results = useQuery({ ...jobResultsQuery(id ?? -1), enabled: id != null });
  const status = useQuery({ ...jobStatusQuery(id ?? -1), enabled: id != null });
  const tag = id == null ? '' : compareTagOf(id, status.data?.variant ?? null);
  const boxes = results.data && sample ? predictionsFor(results.data, sample) : null;
  return useMemo(() => (boxes ? boxes.map((b) => ({ ...b, compare: true, compareTag: tag })) : []), [boxes, tag]);
}

/** Last model-version suffix ("ds2l-p1-p2+ver2-rigid" → "ver2-rigid"), else "#<jobId>". */
export function compareTagOf(jobId: number, variant: string | null): string {
  const last = variant ? variant.split('+').pop() : '';
  return last || `#${jobId}`;
}

export function visibleBoxes(gt: BoxView[] | null, pred: PredState, layers: { gt: boolean; pred: boolean; cmp?: boolean }, compare: BoxView[] = []): BoxView[] {
  const out: BoxView[] = [];
  if (layers.gt && gt) out.push(...gt);
  if (layers.pred && pred.kind === 'ready') out.push(...pred.boxes);
  if (layers.cmp && compare.length) out.push(...compare);
  return out;
}

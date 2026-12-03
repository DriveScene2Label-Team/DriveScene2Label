import type { FrameLabel } from './CatalogFramePrediction';

/** Mapper and geometry for the camera-frame label review (spec v0.3 §5.1, §6.1). */
export type Pt = [number, number];
export type ReviewReason = 'FALSE_POSITIVE' | 'DUPLICATE' | 'WRONG_CLASS' | 'BAD_BOX' | 'OTHER';
export const REVIEW_REASONS: Array<[ReviewReason, string]> = [
  ['FALSE_POSITIVE', '오탐지'], ['DUPLICATE', '중복'], ['WRONG_CLASS', '클래스 오류'], ['BAD_BOX', '박스 부정확'], ['OTHER', '기타'],
];
export const reasonLabel = (reason: ReviewReason | null | undefined) =>
  REVIEW_REASONS.find(([value]) => value === reason)?.[1] ?? '사유 없음';

/** Screen model of one reviewable prediction. `index` is the position in the original `result.labels`. */
export interface ReviewBox {
  index: number;
  name: string;
  corners: Pt[];
  /** Convex hull of the 8 projected corners in image pixels; the 2D box rectangle when no hull exists. */
  hull: Pt[];
  /** Nearest forward distance of the footprint in metres, null when the label has no footprint. */
  distance: number | null;
  footprint?: Pt[];
  box: [number, number, number, number];
}

/** Keeps the original label index before filtering to boxes with 8 projected corners. */
export function toReviewBoxes(labels: readonly FrameLabel[] | undefined): ReviewBox[] {
  return (labels ?? []).map((label, index) => ({ label, index }))
    .filter(({ label }) => label.projectedCorners?.length === 8)
    .map(({ label, index }) => {
      const corners = label.projectedCorners as Pt[];
      const hull = convexHull(corners);
      const footprint = label.footprint?.filter(p => p.length >= 2 && p.every(Number.isFinite)) as Pt[] | undefined;
      return {
        index, name: label.name, corners, footprint: footprint?.length ? footprint : undefined, box: label.box,
        hull: hull.length >= 3 ? hull : rect(label.box),
        distance: footprint?.length ? Math.min(...footprint.map(p => p[0])) : null,
      };
    });
}

const rect = ([x1, y1, x2, y2]: [number, number, number, number]): Pt[] => [[x1, y1], [x2, y1], [x2, y2], [x1, y2]];
const cross = (o: Pt, a: Pt, b: Pt) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);

/** Andrew's monotone chain; counter-clockwise in y-down image space is irrelevant because inHull uses both signs. */
export function convexHull(points: readonly Pt[]): Pt[] {
  const sorted = points.filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]))
    .map(p => [p[0], p[1]] as Pt).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (sorted.length < 3) return sorted;
  const lower: Pt[] = [], upper: Pt[] = [];
  for (const p of sorted) {
    while (lower.length >= 2 && cross(lower[lower.length - 2]!, lower[lower.length - 1]!, p) <= 0) lower.pop();
    lower.push(p);
  }
  for (const p of [...sorted].reverse()) {
    while (upper.length >= 2 && cross(upper[upper.length - 2]!, upper[upper.length - 1]!, p) <= 0) upper.pop();
    upper.push(p);
  }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}

function segmentDistance(p: Pt, a: Pt, b: Pt) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const len = dx * dx + dy * dy;
  const t = len ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len)) : 0;
  return Math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy));
}

/** Point inside a convex polygon, or within `tolerance` of its outline. */
export function inHull(p: Pt, hull: readonly Pt[], tolerance = 0): boolean {
  if (hull.length < 3) return false;
  let pos = false, neg = false;
  for (let i = 0; i < hull.length; i++) {
    const c = cross(hull[i]!, hull[(i + 1) % hull.length]!, p);
    if (c > 0) pos = true;
    if (c < 0) neg = true;
  }
  if (!(pos && neg)) return true;
  return tolerance > 0 && hull.some((a, i) => segmentDistance(p, a, hull[(i + 1) % hull.length]!) <= tolerance);
}

export const near = (a: Pt, b: Pt, tolerance: number) => Math.hypot(a[0] - b[0], a[1] - b[1]) <= tolerance;
const far = (box: ReviewBox) => box.distance ?? Number.POSITIVE_INFINITY;
/** Nearest first; boxes without a distance last; ties keep the label order. */
export const byDistance = (a: ReviewBox, b: ReviewBox) => far(a) - far(b) || a.index - b.index;

/**
 * Click picking (§6.1): the nearest box under the point; clicking the same spot again cycles to the box behind.
 * Returns null when nothing is hit.
 */
export function pickBox(boxes: readonly ReviewBox[], point: Pt, tolerance: number,
  previous: { point: Pt; index: number } | null): ReviewBox | null {
  const hits = boxes.filter(b => inHull(point, b.hull, tolerance)).sort(byDistance);
  if (!hits.length) return null;
  if (previous && near(previous.point, point, tolerance)) {
    const at = hits.findIndex(h => h.index === previous.index);
    if (at >= 0) return hits[(at + 1) % hits.length]!;
  }
  return hits[0]!;
}

export const formatDistance = (distance: number | null) => distance == null ? '거리 정보 없음' : `${distance.toFixed(1)} m`;

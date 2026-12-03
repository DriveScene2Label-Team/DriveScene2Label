/**
 * 3D geometry of the native-frame world view. Every coordinate is in the camera-view frame used by
 * ai-server/services/catalog_scene.py: x forward, y left, z up, metres, camera at the origin.
 *
 * Canonical cuboid order: corner i has box-local bits (a, b, c) = (i >> 2 & 1, i >> 1 & 1, i & 1), i.e. it is
 * p0 + a·e1 + b·e2 + c·e3. This is the order of the AI server's `corners3d` (bottom ring 0, 2, 6, 4; i + 1 above i).
 */
export type Vec3 = [number, number, number];

/** 12 edges of a canonical cuboid: corners that differ in exactly one bit. */
export const CUBOID_EDGES: ReadonlyArray<[number, number]> = [0, 1, 2, 3, 4, 5, 6, 7]
  .flatMap(i => [1, 2, 4].filter(bit => !(i & bit)).map(bit => [i, i | bit] as [number, number]));

/** 6 quads of a canonical cuboid, each as two triangles (12 × 3 indices). */
export const CUBOID_TRIANGLES: readonly number[] = [
  [0, 1, 3, 2], [4, 5, 7, 6], [0, 1, 5, 4], [2, 3, 7, 6], [0, 2, 6, 4], [1, 3, 7, 5],
].flatMap(([a, b, c, d]) => [a!, b!, c!, a!, c!, d!]);

const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const dist = (a: Vec3, b: Vec3) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const finite = (p: unknown): p is Vec3 => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);

/**
 * Reorders 8 cuboid corners given in any order (A2D2 `3d_points`) into the canonical order by finding three edge
 * vectors from corner 0 whose sums reproduce the other corners. Returns null when the points are not a cuboid.
 */
export function canonicalCorners(points: readonly Vec3[]): Vec3[] | null {
  if (points.length !== 8 || !points.every(finite)) return null;
  const p0 = points[0]!;
  const scale = Math.max(...points.map(p => dist(p, p0)));
  const tolerance = Math.max(1e-3, scale * 0.02);
  const find = (q: Vec3) => points.findIndex(p => dist(p, q) <= tolerance);
  for (let a = 1; a < 8; a++) for (let b = a + 1; b < 8; b++) for (let c = b + 1; c < 8; c++) {
    const e = [sub(points[a]!, p0), sub(points[b]!, p0), sub(points[c]!, p0)] as const;
    const out: Vec3[] = [];
    for (let i = 0; i < 8; i++) {
      let q = p0;
      if (i & 4) q = add(q, e[0]);
      if (i & 2) q = add(q, e[1]);
      if (i & 1) q = add(q, e[2]);
      const at = find(q);
      if (at < 0) break;
      out.push(points[at]!);
    }
    if (out.length === 8 && new Set(out).size === 8) return out;
  }
  return null;
}

/** KITTI `label_2` line → canonical corners in the camera-view frame, or null for 2D-only / invalid rows. */
export function kittiCorners(fields: readonly string[], offset: Vec3 = [0, 0, 0]): Vec3[] | null {
  if (fields.length < 15) return null;
  const [h, w, l, x, y, z, ry] = fields.slice(8, 15).map(Number) as [number, number, number, number, number, number, number];
  if (![h, w, l, x, y, z, ry].every(Number.isFinite) || h <= 0 || w <= 0 || l <= 0 || z <= 0) return null;
  const cos = Math.cos(ry), sin = Math.sin(ry);
  const corners: Vec3[] = [];
  for (let i = 0; i < 8; i++) {
    // Box-local KITTI camera axes: length along x, height up (-y, location is the bottom centre), width along z.
    const lx = (i & 4 ? 0.5 : -0.5) * l, ly = (i & 1 ? -h : 0), lz = (i & 2 ? 0.5 : -0.5) * w;
    const cx = cos * lx + sin * lz + x + offset[0], cy = ly + y + offset[1], cz = -sin * lx + cos * lz + z + offset[2];
    corners.push([cz, -cx, -cy]);
  }
  return corners;
}

/** Translation of the rectified color camera (P2) from the KITTI calibration text, as in kitti_center_metrics. */
export function kittiCameraOffset(calibration: string): Vec3 {
  const line = calibration.split(/\r?\n/).find(l => l.startsWith('P2:'));
  const p = line?.split(/\s+/).slice(1).map(Number);
  if (!p || p.length < 12 || !p.every(Number.isFinite)) return [0, 0, 0];
  // Solve P[:, :3] · o = P[:, 3] (Cramer's rule on the 3 × 3 block).
  const m = [[p[0]!, p[1]!, p[2]!], [p[4]!, p[5]!, p[6]!], [p[8]!, p[9]!, p[10]!]];
  const t = [p[3]!, p[7]!, p[11]!];
  const det = (r: number[][]) => r[0]![0]! * (r[1]![1]! * r[2]![2]! - r[1]![2]! * r[2]![1]!)
    - r[0]![1]! * (r[1]![0]! * r[2]![2]! - r[1]![2]! * r[2]![0]!) + r[0]![2]! * (r[1]![0]! * r[2]![1]! - r[1]![1]! * r[2]![0]!);
  const d = det(m);
  if (Math.abs(d) < 1e-9) return [0, 0, 0];
  return [0, 1, 2].map(col => det(m.map((row, r) => row.map((v, c) => (c === col ? t[r]! : v)))) / d) as Vec3;
}

/** Fields of a stored prediction label used by the 3D view (see CatalogFramePrediction `FrameLabel`). */
export interface Label3dSource {
  corners3d?: number[][];
  footprint?: [number, number][];
  projectedCorners?: [number, number][];
  worldBox?: { size?: number[] };
}

export interface Prediction3d { corners: Vec3[]; estimated: boolean }

/**
 * Corners of each prediction label by original index. Results stored since `corners3d` was added are exact.
 * Older results only carry the bottom footprint (x, y) and the projected image corners; for those the box height
 * comes from `worldBox.size` and the bottom z from the pinhole relation v = cy − fy·z / x, with fy fitted from the
 * box heights and cy from bottom corners of boxes at different distances (they stand on one road surface). These
 * boxes are flagged `estimated` so the view can say so.
 */
export function predictionCorners(labels: readonly Label3dSource[] | undefined, imageHeight: number): Map<number, Prediction3d> {
  const out = new Map<number, Prediction3d>();
  if (!labels) return out;
  const legacy: Array<{ index: number; bottom: Array<{ x: number; y: number; vBottom: number; vTop: number }>; h: number }> = [];
  labels.forEach((label, index) => {
    const exact = label.corners3d?.length === 8 && label.corners3d.every(finite) ? label.corners3d as Vec3[] : null;
    if (exact) { out.set(index, { corners: exact, estimated: false }); return; }
    const h = label.worldBox?.size?.[2];
    const fp = label.footprint, pc = label.projectedCorners;
    if (!fp || fp.length !== 4 || !pc || pc.length !== 8 || !Number.isFinite(h) || !(h! > 0)) return;
    // footprint = corners[[0, 2, 6, 4]]; projected corner i + 1 is the corner above bottom corner i.
    const bottom = [0, 2, 6, 4].map((corner, k) => ({ x: fp[k]![0], y: fp[k]![1], vBottom: pc[corner]![1], vTop: pc[corner + 1]![1] }));
    if (bottom.every(b => [b.x, b.y, b.vBottom, b.vTop].every(Number.isFinite) && b.x > 0.05)) legacy.push({ index, bottom, h: h! });
  });
  if (!legacy.length) return out;
  const fySamples = legacy.flatMap(l => l.bottom.map(b => (b.vBottom - b.vTop) * b.x / l.h)).filter(v => v > 0).sort((a, b) => a - b);
  const fy = fySamples[Math.floor(fySamples.length / 2)];
  if (!fy) return out;
  // Regress vBottom = cy − s · (1 / x) over every bottom corner when the boxes span enough depth; else image centre.
  const samples = legacy.flatMap(l => l.bottom.map(b => [1 / b.x, b.vBottom] as const));
  const inv = samples.map(s => s[0]);
  let cy = imageHeight / 2;
  if (legacy.length >= 2 && Math.max(...inv) - Math.min(...inv) >= 0.02) {
    const mx = inv.reduce((a, v) => a + v, 0) / inv.length, my = samples.reduce((a, s) => a + s[1], 0) / samples.length;
    const sxx = samples.reduce((a, s) => a + (s[0] - mx) ** 2, 0), sxy = samples.reduce((a, s) => a + (s[0] - mx) * (s[1] - my), 0);
    const fitted = my - (sxy / sxx) * mx;
    if (Number.isFinite(fitted) && fitted > 0 && fitted < imageHeight) cy = fitted;
  }
  for (const l of legacy) {
    const z = l.bottom.reduce((a, b) => a + (cy - b.vBottom) * b.x / fy, 0) / l.bottom.length;
    const [c0, c2, c6, c4] = l.bottom;
    const ring = [c0!, c2!, c4!, c6!]; // canonical bits: 0 = (−,−), 2 = (−,+), 4 = (+,−), 6 = (+,+)
    const corners: Vec3[] = new Array(8);
    [0, 2, 4, 6].forEach((corner, k) => {
      corners[corner] = [ring[k]!.x, ring[k]!.y, z];
      corners[corner + 1] = [ring[k]!.x, ring[k]!.y, z + l.h];
    });
    out.set(l.index, { corners, estimated: true });
  }
  return out;
}

/** Reference ground height for the grid: a low percentile of LiDAR points ahead of the car, else the box bottoms. */
export function groundLevel(points: Float32Array | null | undefined, boxes: ReadonlyArray<readonly Vec3[]>): number {
  const low: number[] = [];
  if (points) for (let i = 0; i < points.length; i += 3) {
    const x = points[i]!, y = points[i + 1]!;
    if (x > 3 && x < 40 && Math.abs(y) < 10) low.push(points[i + 2]!);
  }
  if (low.length >= 50) { low.sort((a, b) => a - b); return low[Math.floor(low.length * 0.03)]!; }
  const bottoms = boxes.map(c => Math.min(...c.map(p => p[2]))).sort((a, b) => a - b);
  return bottoms.length ? bottoms[Math.floor(bottoms.length / 2)]! : -1.6;
}

/** Centre and top-centre of a cuboid (for the click anchor and the class label). */
export function cuboidAnchors(corners: readonly Vec3[]): { center: Vec3; top: Vec3 } {
  const center = corners.reduce<Vec3>((a, p) => [a[0] + p[0] / 8, a[1] + p[1] / 8, a[2] + p[2] / 8], [0, 0, 0]);
  return { center, top: [center[0], center[1], Math.max(...corners.map(p => p[2]))] };
}

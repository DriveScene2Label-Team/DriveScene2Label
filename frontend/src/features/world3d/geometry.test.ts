import { describe, expect, it } from 'vitest';
import { CUBOID_EDGES, CUBOID_TRIANGLES, canonicalCorners, groundLevel, kittiCameraOffset, kittiCorners, predictionCorners, type Vec3 } from './geometry';

/** Canonical corners of an axis-aligned box (length along x, width along y, height along z). */
function box(center: Vec3, [l, w, h]: Vec3): Vec3[] {
  return Array.from({ length: 8 }, (_, i) => [
    center[0] + (i & 4 ? 0.5 : -0.5) * l, center[1] + (i & 2 ? 0.5 : -0.5) * w, center[2] + (i & 1 ? 0.5 : -0.5) * h]);
}

describe('cuboid topology', () => {
  it('has 12 edges and 12 triangles, each edge along one axis', () => {
    expect(CUBOID_EDGES).toHaveLength(12);
    expect(CUBOID_TRIANGLES).toHaveLength(36);
    const c = box([0, 0, 0], [4, 2, 1]);
    for (const [a, b] of CUBOID_EDGES) expect(c[a]!.filter((v, k) => v !== c[b]![k]).length).toBe(1);
  });

  it('reorders A2D2 3d_points given in another order into the canonical order', () => {
    const c = box([12, -2, -0.8], [4.4, 1.9, 1.6]);
    // A2D2 tutorial order: bottom rear-left, front-left, front-right, rear-right, then the top ring.
    const a2d2 = [c[2]!, c[6]!, c[4]!, c[0]!, c[3]!, c[7]!, c[5]!, c[1]!];
    const canonical = canonicalCorners(a2d2)!;
    expect(canonical).not.toBeNull();
    for (const [a, b] of CUBOID_EDGES) {
      const d = canonical[a]!.map((v, k) => Math.abs(v - canonical[b]![k]!));
      expect(d.filter(v => v > 1e-9)).toHaveLength(1);
    }
    expect(new Set(canonical).size).toBe(8);
  });

  it('rejects points that are not a cuboid', () => {
    const c = box([0, 0, 0], [2, 2, 2]);
    c[7] = [9, 9, 9];
    expect(canonicalCorners(c)).toBeNull();
    expect(canonicalCorners(c.slice(0, 7))).toBeNull();
  });
});

describe('KITTI ground truth', () => {
  it('converts a label_2 row (camera x right, y down, z forward; bottom centre) into forward-left-up corners', () => {
    // Car 10 m ahead, 2 m to the right, camera 1.65 m above the road, heading along camera x (ry = 0).
    const fields = 'Car 0 0 0 0 0 0 0 1.5 1.8 4.0 2.0 1.65 10.0 0'.split(' ');
    const c = kittiCorners(fields)!;
    const range = (axis: number, pts: Vec3[] = c) => [Math.min(...pts.map(p => p[axis]!)), Math.max(...pts.map(p => p[axis]!))].map(v => Math.round(v * 1000) / 1000 + 0);
    expect(range(0)).toEqual([9.1, 10.9]);   // forward = z ± width / 2
    expect(range(1)).toEqual([-4, 0]);       // left = −x, length 4 m centred 2 m to the right
    expect(range(2)).toEqual([-1.65, -0.15]); // up = −y, bottom on the road
    expect(c[1]![2]! - c[0]![2]!).toBeCloseTo(1.5); // corner i + 1 sits above corner i
  });

  it('skips 2D-only rows and applies the P2 camera offset', () => {
    expect(kittiCorners('Car 0 0 0 0 0 0 0 -1 -1 -1 -1000 -1000 -1000 -10'.split(' '))).toBeNull();
    const calibration = 'P0: 1 0 0 0 0 1 0 0 0 0 1 0\nP2: 700 0 600 42 0 700 180 0 0 0 1 0\n';
    const offset = kittiCameraOffset(calibration);
    expect(offset.map(v => Math.round(v * 1000) / 1000)).toEqual([0.06, 0, 0]);
    const shifted = kittiCorners('Car 0 0 0 0 0 0 0 1.5 1.8 4.0 0 1.65 10.0 0'.split(' '), offset)!;
    const left = shifted.map(p => p[1]);
    expect(Math.min(...left)).toBeCloseTo(-2.06, 5);
    expect(Math.max(...left)).toBeCloseTo(1.94, 5);
    expect(kittiCameraOffset('garbage')).toEqual([0, 0, 0]);
  });
});

describe('prediction corners', () => {
  it('uses stored corners3d exactly', () => {
    const corners = box([15, 1, -0.9], [4, 2, 1.5]);
    const out = predictionCorners([{ corners3d: corners }], 1208);
    expect(out.get(0)).toEqual({ corners, estimated: false });
  });

  it('reconstructs older results from the footprint, box height and projected corners', () => {
    // Pinhole camera with the A2D2 front-centre vertical intrinsics; boxes stand on a road 1.6 m below the camera.
    const fy = 1783.4, cy = 684.4, fx = 1687.3, cx = 965.4;
    const project = (p: Vec3): [number, number] => [cx - fx * p[1] / p[0], cy - fy * p[2] / p[0]];
    const truth = [box([12, 2, -0.85], [4.2, 1.9, 1.5]), box([30, -3, -0.6], [10, 2.5, 2]), box([8, -1, -0.75], [0.6, 0.6, 1.7])];
    const labels = truth.map(c => ({
      footprint: [0, 2, 6, 4].map(i => [c[i]![0], c[i]![1]] as [number, number]),
      projectedCorners: c.map(project),
      worldBox: { size: [0, 0, c[1]![2]! - c[0]![2]!] },
    }));
    labels.unshift({ footprint: undefined as never, projectedCorners: [], worldBox: { size: [1, 1, 1] } }); // unusable label
    const out = predictionCorners(labels, 1208);
    expect(out.has(0)).toBe(false);
    truth.forEach((c, k) => {
      const got = out.get(k + 1)!;
      expect(got.estimated).toBe(true);
      got.corners.forEach((p, i) => p.forEach((v, axis) => expect(v).toBeCloseTo(c[i]![axis]!, 2)));
    });
  });

  it('falls back to the image centre when a single box cannot separate cy from its height', () => {
    const c = box([20, 0, -0.9], [4, 2, 1.5]);
    const project = (p: Vec3): [number, number] => [960 - 1700 * p[1] / p[0], 604 - 1700 * p[2] / p[0]];
    const out = predictionCorners([{ footprint: [0, 2, 6, 4].map(i => [c[i]![0], c[i]![1]] as [number, number]),
      projectedCorners: c.map(project), worldBox: { size: [2, 4, 1.5] } }], 1208);
    out.get(0)!.corners.forEach((p, i) => expect(p[2]).toBeCloseTo(c[i]![2], 2));
  });
});

describe('ground level', () => {
  it('uses a low percentile of LiDAR points ahead, else the median box bottom', () => {
    const points = new Float32Array(Array.from({ length: 200 }, (_, i) => [5 + (i % 30), (i % 7) - 3, i < 150 ? -1.7 : 0.5]).flat());
    expect(groundLevel(points, [])).toBeCloseTo(-1.7);
    expect(groundLevel(null, [box([10, 0, -1], [2, 2, 1]), box([20, 0, -0.9], [2, 2, 1]), box([30, 0, -1.2], [2, 2, 1])])).toBeCloseTo(-1.5);
    expect(groundLevel(null, [])).toBe(-1.6);
  });
});

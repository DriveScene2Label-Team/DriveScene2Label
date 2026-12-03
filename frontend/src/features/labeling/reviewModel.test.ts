import { describe, expect, it } from 'vitest';
import type { FrameLabel } from './CatalogFramePrediction';
import { convexHull, inHull, pickBox, toReviewBoxes, type Pt } from './reviewModel';

/** Projected cuboid whose 8 corners span the given image rectangle (front face slightly inset). */
function cuboid(name: string, [x1, y1, x2, y2]: [number, number, number, number], forward: number): FrameLabel {
  const back: Pt[] = [[x1 + 4, y1 + 4], [x2 - 4, y1 + 4], [x2 - 4, y2 - 4], [x1 + 4, y2 - 4]];
  const front: Pt[] = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]];
  return { name, score: 1, box: [x1, y1, x2, y2], projectedCorners: [...front, ...back],
    footprint: [[forward, -1], [forward, 1], [forward + 4, 1], [forward + 4, -1]] };
}

describe('review mapper', () => {
  it('keeps the original label index and drops labels without 8 projected corners', () => {
    const legacy: FrameLabel = { name: 'car', score: 1, box: [0, 0, 10, 10] };
    const boxes = toReviewBoxes([legacy, cuboid('pedestrian', [10, 10, 50, 90], 7.2), cuboid('car', [100, 10, 200, 90], 21.4)]);
    expect(boxes.map(b => [b.index, b.name, b.distance])).toEqual([[1, 'pedestrian', 7.2], [2, 'car', 21.4]]);
  });

  it('builds the convex hull of the projected corners and falls back to the 2D box', () => {
    expect(convexHull([[0, 0], [10, 0], [10, 10], [0, 10], [5, 5], [2, 2]]).length).toBe(4);
    const flat: FrameLabel = { name: 'car', score: 1, box: [1, 2, 3, 4], projectedCorners: Array.from({ length: 8 }, () => [5, 5] as Pt) };
    expect(toReviewBoxes([flat])[0]!.hull).toEqual([[1, 2], [3, 2], [3, 4], [1, 4]]);
  });

  it('tests points inside the hull with a pixel tolerance', () => {
    const square: Pt[] = [[0, 0], [10, 0], [10, 10], [0, 10]];
    expect(inHull([5, 5], square)).toBe(true);
    expect(inHull([13, 5], square)).toBe(false);
    expect(inHull([13, 5], square, 4)).toBe(true);
    expect(inHull([10, 10], square)).toBe(true);
  });
});

describe('click picking', () => {
  const boxes = toReviewBoxes([cuboid('far car', [0, 0, 100, 100], 20), cuboid('near bicycle', [20, 20, 80, 80], 9.8)]);

  it('picks the nearest box first and cycles to the box behind on a second click at the same spot', () => {
    const first = pickBox(boxes, [50, 50], 4, null)!;
    expect(first.name).toBe('near bicycle');
    const second = pickBox(boxes, [51, 50], 4, { point: [50, 50], index: first.index })!;
    expect(second.name).toBe('far car');
    expect(pickBox(boxes, [51, 51], 4, { point: [51, 50], index: second.index })!.name).toBe('near bicycle');
  });

  it('starts from the nearest box when the click moved, and returns null on an empty spot', () => {
    expect(pickBox(boxes, [60, 60], 4, { point: [10, 10], index: boxes[0]!.index })!.name).toBe('near bicycle');
    expect(pickBox(boxes, [5, 5], 4, null)!.name).toBe('far car');
    expect(pickBox(boxes, [300, 300], 4, null)).toBeNull();
  });
});

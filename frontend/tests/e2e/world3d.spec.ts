import { expect, test, type Page } from '@playwright/test';

// Native-frame 3D scene ("카메라 + 3D"). The route mock follows the Spring camera-frame endpoints: …/lidar serves the
// A2D2 NPZ (points.npy N × 3, camera-view frame), …/boxes the A2D2 label3D JSON or the KITTI label_2 text, …/label the
// stored VESPA result. Labels follow ai-server/services/catalog_scene.py (corners3d in canonical order); `bicycle` is
// an older result without corners3d, reconstructed from its projection.
type Vec3 = [number, number, number];
const F = 500, CX = 320, CY = 240;
const project = (p: Vec3): [number, number] => [CX - F * p[1] / p[0], CY - F * p[2] / p[0]];
const cuboid = (c: Vec3, [l, w, h]: Vec3): Vec3[] => Array.from({ length: 8 }, (_, i) =>
  [c[0] + (i & 4 ? 0.5 : -0.5) * l, c[1] + (i & 2 ? 0.5 : -0.5) * w, c[2] + (i & 1 ? 0.5 : -0.5) * h]);
function label(name: string, center: Vec3, size: Vec3, exact = true) {
  const corners = cuboid(center, size);
  const uv = corners.map(project);
  const us = uv.map(p => p[0]), vs = uv.map(p => p[1]);
  return { name, score: 1, box: [Math.min(...us), Math.min(...vs), Math.max(...us), Math.max(...vs)], projectedCorners: uv,
    footprint: [0, 2, 6, 4].map(i => [corners[i]![0], corners[i]![1]]),
    worldBox: { translation: center, size: [size[1], size[0], size[2]], rotation: [1, 0, 0, 0], detection_name: name, detection_score: 1 },
    ...(exact ? { corners3d: corners } : {}) };
}
const RESULT = { width: 640, height: 480, elapsedSeconds: 2.1, geometryVersion: 2, isKeyframe: true, labels: [
  label('car', [14, 1.5, -0.85], [4.2, 1.9, 1.5]),
  label('pedestrian', [8, -2.5, -0.75], [0.6, 0.6, 1.7]),
  label('bicycle', [11, -0.6, -1.0], [1.8, 0.6, 1.2], false),
] };
const IMAGE = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"><rect width="640" height="480" fill="#4b5563"/></svg>';
const entry = (id: number, sensorKind: string) => ({ id, name: `${sensorKind}-native.zip`, version: 'native', sensorKind, sceneCount: 1,
  frameCount: 2, fileCount: 2, hasCamera: true, hasRadar: false, convertedInput: false, hasLabels: true, sizeBytes: 1, canDelete: false });
const LIDAR = entry(21, 'lidar'), CAMERA = entry(22, 'camera');

/** Road plane plus a shell of points on the car, as float32 N × 3. */
function scan(): Float32Array {
  const pts: number[] = [];
  for (let x = 2; x <= 50; x += 0.5) for (let y = -15; y <= 15; y += 0.5) pts.push(x, y, -1.6);
  for (let k = 0; k < 400; k++) pts.push(11.9 + (k % 20) * 0.01, 0.6 + (k % 19) * 0.1, -1.5 + Math.floor(k / 20) * 0.075);
  return new Float32Array(pts);
}
const CRC = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
const crc32 = (b: Uint8Array) => { let c = 0xffffffff; for (const v of b) c = CRC[(c ^ v) & 0xff]! ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
/** Stored (uncompressed) NPZ with one `points.npy` member, like np.savez. */
function npz(points: Float32Array): Buffer {
  let header = `{'descr': '<f4', 'fortran_order': False, 'shape': (${points.length / 3}, 3), }`;
  header += ' '.repeat(63 - ((10 + header.length) % 64)) + '\n';
  const npy = Buffer.concat([Buffer.from([0x93]), Buffer.from('NUMPY'), Buffer.from([1, 0]), Buffer.from(new Uint16Array([header.length]).buffer),
    Buffer.from(header, 'latin1'), Buffer.from(points.buffer)]);
  const name = Buffer.from('points.npy'), crc = crc32(npy);
  const local = Buffer.alloc(30); local.writeUInt32LE(0x04034b50, 0); local.writeUInt16LE(20, 4); local.writeUInt32LE(crc, 14);
  local.writeUInt32LE(npy.length, 18); local.writeUInt32LE(npy.length, 22); local.writeUInt16LE(name.length, 26);
  const central = Buffer.alloc(46); central.writeUInt32LE(0x02014b50, 0); central.writeUInt16LE(20, 4); central.writeUInt16LE(20, 6);
  central.writeUInt32LE(crc, 16); central.writeUInt32LE(npy.length, 20); central.writeUInt32LE(npy.length, 24); central.writeUInt16LE(name.length, 28);
  const centralAt = local.length + name.length + npy.length;
  const end = Buffer.alloc(22); end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(1, 8); end.writeUInt16LE(1, 10);
  end.writeUInt32LE(central.length + name.length, 12); end.writeUInt32LE(centralAt, 16);
  return Buffer.concat([local, name, npy, central, name, end]);
}
const SCAN = scan();
// A2D2 label3D: 3d_points in the tutorial order (bottom rear-left, front-left, front-right, rear-right, then top).
const gt = cuboid([14.2, 1.6, -0.85], [4.3, 1.9, 1.5]);
const A2D2_BOXES = { box_0: { class: 'Car', '3d_points': [gt[2], gt[6], gt[4], gt[0], gt[3], gt[7], gt[5], gt[1]] } };
// KITTI label_2: car 12 m ahead, 1.5 m to the right, bottom on a road 1.65 m below the camera.
const KITTI_BOXES = 'Car 0.00 0 -1.57 300 200 400 260 1.50 1.80 4.20 1.50 1.65 12.00 0.00\nDontCare -1 -1 -10 0 0 10 10 -1 -1 -1 -1000 -1000 -1000 -10\n';

async function mockApi(page: Page) {
  const calls = { lidar: 0 };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (path === '/api/datasets/library') return json([LIDAR, CAMERA]);
    const list = path.match(/^\/api\/datasets\/(\d+)\/camera-frames$/);
    if (list) return json([1, 2].map(n => ({ id: Number(list[1]) * 10 + n, imagePath: `seq/cam_front_center/frame_${n}.png`, split: 'training',
      width: 640, height: 480, hasMask: false, hasBoxes: true })));
    const asset = path.match(/^\/api\/datasets\/(\d+)\/camera-frames\/(\d+)\/(image|label|boxes|lidar|calibration)$/);
    const lidar = asset?.[1] === String(LIDAR.id);
    if (asset?.[3] === 'image') return route.fulfill({ contentType: 'image/svg+xml', body: IMAGE });
    if (asset?.[3] === 'label') return json({ frameId: Number(asset[2]), status: 'COMPLETED', errorCode: null, result: RESULT,
      review: { resultKey: 'r1', version: 0, staleCount: 0, deleted: [] } });
    if (asset?.[3] === 'boxes') return lidar ? json(A2D2_BOXES) : route.fulfill({ contentType: 'text/plain', body: KITTI_BOXES });
    if (asset?.[3] === 'lidar' && lidar) { calls.lidar++; return route.fulfill({ contentType: 'application/octet-stream', body: npz(SCAN) }); }
    return json({ code: 'HTTP_404', message: 'not mocked' }, 404);
  });
  return calls;
}

const world = (page: Page) => page.locator('.world3d');
async function clickBox(page: Page, index: number, modifiers: Array<'Shift'> = []) {
  const anchor = await page.locator(`.w3-anchor[data-review-index="${index}"]`).boundingBox();
  for (const m of modifiers) await page.keyboard.down(m);
  await page.mouse.click(anchor!.x, anchor!.y);
  for (const m of modifiers) await page.keyboard.up(m);
}

test('LiDAR 데이터는 3D 장면에 점군·GT·예측 박스를 함께 그리고 이전 결과는 추정 높이임을 알린다', async ({ page }) => {
  const calls = await mockApi(page);
  await page.goto(`/datasets/${LIDAR.id}/frames?frame=1`);
  await expect(world(page)).toHaveAttribute('data-points', String(SCAN.length / 3));
  await expect(world(page)).toHaveAttribute('data-gt', '1');
  await expect(world(page)).toHaveAttribute('data-pred', '3');
  await expect(world(page).locator('canvas')).toBeVisible();
  await expect(world(page)).toHaveAccessibleName(/^3D 장면 · 점 [\d,]+개 · GT 1개 · 예측 3개$/);
  await expect(world(page).getByText(/박스 높이를 이미지 투영으로 추정했어요/)).toBeVisible();
  await expect(page.locator('.w3-tag', { hasText: /^Car$/ })).toBeVisible();
  // The next frame's scan is prefetched for playback.
  await expect.poll(() => calls.lidar).toBe(2);

  await page.getByRole('button', { name: '클래스 이름', exact: true }).click();
  await expect(page.locator('.w3-tag', { hasText: /^Car$/ })).toHaveCount(0);
  await page.getByRole('button', { name: 'GT', exact: true }).click();
  await expect(world(page)).toHaveAttribute('data-gt', '0');

  await world(page).getByRole('button', { name: '위에서' }).click();
  await expect(world(page).getByRole('button', { name: '위에서' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('group', { name: '보기 방식' }).getByRole('button', { name: '카메라', exact: true }).click();
  await expect(world(page)).toHaveCount(0);
});

test('3D 박스 클릭은 카메라 화면과 같은 검수 선택이고 Delete로 삭제 대기 상태가 된다', async ({ page }) => {
  await mockApi(page);
  await page.goto(`/datasets/${LIDAR.id}/frames?frame=1`);
  await expect(world(page)).toHaveAttribute('data-pred', '3');
  await clickBox(page, 0);
  await expect(page.locator('.w3-anchor[data-review-index="0"]')).toHaveAttribute('data-state', 'selected');
  await expect(page.locator('.native-image').getByRole('button', { name: /^예측 car / })).toHaveAttribute('aria-pressed', 'true');

  await clickBox(page, 1, ['Shift']);
  await expect(page.locator('.w3-anchor[data-state="selected"]')).toHaveCount(2);
  await page.keyboard.press('Delete');
  await expect(page.getByText('저장 안 됨 2건')).toBeVisible();
  await expect(page.locator('.w3-anchor[data-state="deleted"]')).toHaveCount(2);
  await expect(page.locator('.w3-tag', { hasText: 'car · 삭제됨' })).toBeVisible();

  // Dragging rotates the view without changing the selection; a click on empty space clears it.
  const area = (await world(page).boundingBox())!;
  await page.mouse.move(area.x + area.width * 0.5, area.y + 30);
  await page.mouse.down();
  await page.mouse.move(area.x + area.width * 0.3, area.y + 60, { steps: 5 });
  await page.mouse.up();
  await clickBox(page, 2);
  await expect(page.locator('.w3-anchor[data-review-index="2"]')).toHaveAttribute('data-state', 'selected');
  await page.mouse.click(area.x + area.width - 20, area.y + 60);
  await expect(page.locator('.w3-anchor[data-state="selected"]')).toHaveCount(0);
});

test('LiDAR가 없는 KITTI형 데이터는 GT 3D 필드로 박스만 그린다', async ({ page }) => {
  const calls = await mockApi(page);
  await page.goto(`/datasets/${CAMERA.id}/frames?frame=1&view=bev`);
  await expect(world(page)).toHaveAttribute('data-gt', '1');
  await expect(world(page)).toHaveAttribute('data-points', '0');
  await expect(world(page).getByText('LiDAR가 없는 데이터라 박스만 표시해요.')).toBeVisible();
  expect(calls.lidar).toBe(0);
});

test('3D 렌더러를 초기화할 수 없으면 기존 평면도에서 검토한다', async ({ page }) => {
  await page.addInitScript(() => {
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = new Proxy(getContext, {
      apply(target, canvas, args) {
        // The capability probe succeeds, but the actual renderer cannot obtain its context.
        if (args[0] === 'webgl2' && args[1]) return null;
        return Reflect.apply(target, canvas, args);
      },
    });
  });
  await mockApi(page);
  await page.goto(`/datasets/${CAMERA.id}/frames?frame=1&view=bev`);
  const plan = page.getByRole('group', { name: '전방 카메라 좌표 기준 3D 박스 평면도' });
  await expect(plan).toBeVisible();
  await expect(plan.getByLabel('평면도 예측 car', { exact: true })).toBeVisible();
});

import { expect, test, type Page } from '@playwright/test';

// Camera-frame label review (spec v0.3 AC-01, AC-02, AC-04). The route mock follows the Spring DTOs of
// GET …/label (State + review) and PUT …/label/review (SavedReview) and keeps the saved review across reloads.
const DATASET = { id: 12, name: 'kitti-object.zip', version: 'kitti-object-camera', sensorKind: 'camera', sceneCount: 1, frameCount: 2,
  fileCount: 2, hasCamera: true, hasRadar: false, convertedInput: false, hasLabels: true, sizeBytes: 1, canDelete: false };
const FRAMES = [11, 12].map(id => ({ id, imagePath: `training/image_2/0000${id}.png`, split: 'training', width: 640, height: 480, hasMask: false, hasBoxes: false }));
type Rect = [number, number, number, number];
const cuboid = (name: string, [x1, y1, x2, y2]: Rect, forward: number) => ({
  name, score: 1, box: [x1, y1, x2, y2],
  projectedCorners: [[x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1 + 6, y1 + 6], [x2 - 6, y1 + 6], [x2 - 6, y2 - 6], [x1 + 6, y2 - 6]],
  footprint: [[forward, -1], [forward, 1], [forward + 4, 1], [forward + 4, -1]],
  worldBox: { translation: [forward + 2, 0, 0], size: [2, 4, 1.5], rotation: [1, 0, 0, 0], detection_name: name, detection_score: 1 },
});
const RESULT = { width: 640, height: 480, elapsedSeconds: 2.1, geometryVersion: 2, isKeyframe: true,
  labels: [cuboid('car', [100, 100, 400, 400], 21.4), cuboid('bicycle', [200, 200, 300, 300], 9.8), cuboid('pedestrian', [460, 150, 540, 350], 7.2)] };
const IMAGE = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"><rect width="640" height="480" fill="#4b5563"/></svg>';

async function mockReviewApi(page: Page, beforeSave?: () => Promise<void>) {
  const server = { version: 0, deleted: new Map<number, string | null>(), puts: [] as unknown[] };
  const review = () => ({ resultKey: 'r1', version: server.version, staleCount: 0,
    deleted: [...server.deleted].sort(([a], [b]) => a - b).map(([index, reason]) => ({ index, reason })) });
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (path === '/api/datasets/library') return json([DATASET]);
    if (path === `/api/datasets/${DATASET.id}/camera-frames`) return json(FRAMES);
    const frame = path.match(/\/camera-frames\/(\d+)\/(image|label|label\/review)$/);
    if (frame?.[2] === 'image') return route.fulfill({ contentType: 'image/svg+xml', body: IMAGE });
    if (frame?.[2] === 'label') return json({ frameId: Number(frame[1]), status: 'COMPLETED', errorCode: null, result: RESULT, review: review() });
    if (frame?.[2] === 'label/review' && route.request().method() === 'PUT') {
      const body = route.request().postDataJSON() as { expectedVersion: number; changes: Array<{ index: number; deleted: boolean; reason?: string }> };
      server.puts.push(body);
      await beforeSave?.();
      if (body.expectedVersion !== server.version) return json({ code: 'VERSION_CONFLICT', message: '다른 곳에서 먼저 저장했어요.' }, 409);
      for (const c of body.changes) if (c.deleted) server.deleted.set(c.index, c.reason ?? null); else server.deleted.delete(c.index);
      server.version += 1;
      return json({ ...review(), applied: body.changes.length });
    }
    return json({ code: 'HTTP_404', message: 'not mocked' }, 404);
  });
  return server;
}

/** Clicks an image-pixel coordinate of the camera SVG (viewBox = image pixels). */
async function clickImage(page: Page, x: number, y: number, options: { button?: 'left' | 'right' } = {}) {
  const point = await page.locator('.native-image svg').evaluate((svg, [px, py]) => {
    const m = (svg as SVGSVGElement).getScreenCTM()!;
    const p = new DOMPoint(px, py).matrixTransform(m);
    return { x: p.x, y: p.y };
  }, [x, y]);
  await page.mouse.click(point.x, point.y, options);
}
const box = (page: Page, name: string) => page.locator('.native-image').getByRole('button', { name: new RegExp(`^예측 ${name} `) });

test('AC-02 겹친 박스는 첫 클릭에 가까운 박스, 같은 자리 재클릭에 뒤 박스를 고른다', async ({ page }) => {
  await mockReviewApi(page);
  await page.goto(`/datasets/${DATASET.id}/frames?frame=1`);
  await expect(box(page, 'bicycle')).toBeVisible();
  await clickImage(page, 250, 250);
  await expect(box(page, 'bicycle')).toHaveAttribute('aria-pressed', 'true');
  await expect(box(page, 'car')).toHaveAttribute('aria-pressed', 'false');
  await clickImage(page, 251, 250);
  await expect(box(page, 'car')).toHaveAttribute('aria-pressed', 'true');
  await expect(box(page, 'bicycle')).toHaveAttribute('aria-pressed', 'false');
  await clickImage(page, 600, 450);
  await expect(page.locator('.pred-box.is-selected')).toHaveCount(0);
});

test('AC-01 박스 클릭 → Delete → 저장 → 새로고침 뒤에도 삭제 상태와 v+1이 유지된다', async ({ page }) => {
  const server = await mockReviewApi(page);
  await page.goto(`/datasets/${DATASET.id}/frames?frame=1`);
  await clickImage(page, 500, 250);
  await expect(box(page, 'pedestrian')).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Delete');
  await expect(page.getByText('저장 안 됨 1건')).toBeVisible();
  await expect(page.locator('.pred-box.is-deleted')).toHaveCount(1);
  await page.getByRole('button', { name: '저장', exact: true }).click();
  await expect(page.getByText('라벨 변경 1건 저장됨')).toBeVisible();
  expect(server.puts).toEqual([{ resultKey: 'r1', expectedVersion: 0, changes: [{ index: 2, deleted: true, reason: 'FALSE_POSITIVE' }] }]);

  await page.reload();
  await expect(box(page, 'pedestrian')).toHaveAttribute('aria-label', /삭제됨/);
  await page.getByRole('button', { name: /^객체/ }).click();
  await expect(page.getByText(/활성 2 · 삭제 1 · 선택 0 · v1/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'pedestrian 7.2 m 복원' })).toBeVisible();
  await page.keyboard.press('h');
  await expect(box(page, 'pedestrian')).toHaveCount(0);
});

test('AC-04 저장하지 않고 다음 프레임·재생을 누르면 확인창이 뜨고 취소하면 현재 프레임에 머문다', async ({ page }) => {
  await mockReviewApi(page);
  await page.goto(`/datasets/${DATASET.id}/frames?frame=1`);
  await clickImage(page, 500, 250);
  await page.keyboard.press('Delete');
  await expect(page.getByText('저장 안 됨 1건')).toBeVisible();

  await page.getByRole('button', { name: '다음 프레임' }).click();
  const dialog = page.getByRole('alertdialog');
  await expect(dialog).toContainText('저장하지 않은 변경 1건');
  await dialog.getByRole('button', { name: '취소' }).click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/frame=1/);
  await expect(page.getByRole('group', { name: /000011\.png/ })).toBeVisible();

  await page.getByRole('button', { name: '재생' }).click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '취소' }).click();
  await expect(page).toHaveURL(/frame=1/);
  await expect(page.getByRole('button', { name: '재생' })).toBeVisible();

  await page.getByRole('button', { name: '다음 프레임' }).click();
  await dialog.getByRole('button', { name: '저장 안 함' }).click();
  await expect(page).toHaveURL(/frame=2/);
  await expect(page.getByText(/저장 안 됨/)).toHaveCount(0);
});

test('저장 응답을 기다리는 동안 추가 편집과 프레임 이동을 막고 저장 후 다시 편집할 수 있다', async ({ page }) => {
  let finishSave!: () => void;
  const response = new Promise<void>(resolve => { finishSave = resolve; });
  const server = await mockReviewApi(page, () => response);
  await page.goto(`/datasets/${DATASET.id}/frames?frame=1`);
  await expect(box(page, 'pedestrian')).toBeVisible();
  await clickImage(page, 500, 250);
  await page.keyboard.press('Delete');
  await clickImage(page, 250, 250);
  await page.getByRole('button', { name: /^객체/ }).click();
  await page.getByRole('button', { name: '저장', exact: true }).click();
  await expect.poll(() => server.puts.length).toBe(1);
  try {
    await expect(page.getByRole('button', { name: 'bicycle 9.8 m 삭제' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'pedestrian 7.2 m 복원' })).toBeDisabled();
    await expect(box(page, 'bicycle')).toHaveAttribute('aria-disabled', 'true');
    await page.keyboard.press('Delete');
    await page.keyboard.press('Control+z');
    await clickImage(page, 250, 250, { button: 'right' });
    await expect(page.getByRole('menu', { name: '예측 박스 메뉴' })).toHaveCount(0);
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: '다음 프레임' }).click();
    await expect(page).toHaveURL(/frame=1/);
    await expect(page.getByRole('alertdialog')).toHaveCount(0);
    await expect(page.getByText('저장 안 됨 1건')).toBeVisible();
  } finally {
    finishSave();
  }
  await expect(page.getByText('라벨 변경 1건 저장됨')).toBeVisible();
  expect([...server.deleted.keys()]).toEqual([2]);
  await expect(page.getByRole('button', { name: 'bicycle 9.8 m 삭제' })).toBeEnabled();
  await page.getByRole('button', { name: 'bicycle 9.8 m 삭제' }).click();
  await expect(page.getByText('저장 안 됨 1건')).toBeVisible();
  await page.getByRole('button', { name: '저장', exact: true }).click();
  await expect.poll(() => server.puts.length).toBe(2);
  await page.reload();
  await expect(box(page, 'bicycle')).toHaveAttribute('aria-label', /삭제됨/);
  await expect(box(page, 'pedestrian')).toHaveAttribute('aria-label', /삭제됨/);
});

test('예측을 숨기면 선택과 메뉴가 사라지고 보이지 않는 박스는 클릭하거나 삭제할 수 없다', async ({ page }) => {
  const server = await mockReviewApi(page);
  await page.goto(`/datasets/${DATASET.id}/frames?frame=1`);
  await expect(box(page, 'bicycle')).toBeVisible();
  await clickImage(page, 250, 250, { button: 'right' });
  await expect(page.getByRole('menu', { name: '예측 박스 메뉴' })).toBeVisible();
  await page.getByRole('button', { name: '예측', exact: true }).click();
  await expect(page.locator('.pred-box')).toHaveCount(0);
  await expect(page.getByRole('menu', { name: '예측 박스 메뉴' })).toHaveCount(0);
  await page.keyboard.press('Delete');
  await expect(page.getByText(/저장 안 됨/)).toHaveCount(0);
  await clickImage(page, 250, 250);
  await page.keyboard.press('Delete');
  await expect(page.getByText(/저장 안 됨/)).toHaveCount(0);
  await clickImage(page, 250, 250, { button: 'right' });
  await expect(page.getByRole('menu', { name: '예측 박스 메뉴' })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.getByText(/저장 안 됨/)).toHaveCount(0);
  expect(server.puts).toEqual([]);
  await page.getByRole('button', { name: '예측', exact: true }).click();
  await expect(page.locator('.pred-box.is-selected')).toHaveCount(0);
  await expect(page.locator('.pred-box.is-deleted')).toHaveCount(0);
  await clickImage(page, 250, 250);
  await expect(box(page, 'bicycle')).toHaveAttribute('aria-pressed', 'true');
});

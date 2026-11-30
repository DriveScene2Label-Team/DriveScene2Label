import { expect, test, type Download } from '@playwright/test';
import { DATASET, installMockApi, openTab, preferJobsTab } from './fixtures/mockApi';

type RevisionJson = { version: number; results: Record<string, Array<{ prediction_id: number }>> };

async function downloadedJson(download: Download): Promise<RevisionJson> {
  const stream = await download.createReadStream();
  if (!stream) throw new Error('Download stream is unavailable');
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(Buffer.from(chunk));
  return JSON.parse(Buffer.concat(chunks).toString('utf8')) as RevisionJson;
}

test('삭제 draft는 v1으로 저장되고, 새로고침 뒤 v0/v1/v2와 JSON 다운로드가 맞는다', async ({ page }) => {
  await preferJobsTab(page);
  await installMockApi(page, { jobSequence: ['COMPLETED'], revisionRecording: true });
  await page.goto(`/scenes/21?dataset=${DATASET.id}&job=41`);
  await expect(page.locator('[data-status="COMPLETED"]')).toBeVisible({ timeout: 15_000 });

  await openTab(page, '객체');
  const prediction = page.getByRole('table').getByRole('row', { name: /^예측 car,/ });
  await expect(prediction).toBeVisible();
  await prediction.click();
  await page.getByTestId('object-detail').getByRole('button', { name: '선택 박스 삭제' }).click();
  await expect(page.locator('.cam-tile g[data-source="VESPA"]')).toHaveCount(0);

  await openTab(page, '자동 라벨링');
  const panel = page.getByTestId('label-revisions');
  await expect(panel.getByText(/저장하지 않은 변경 1개/)).toBeVisible();
  await panel.getByTestId('save-label-revision').click();
  const selector = panel.getByTestId('revision-select');
  await expect(selector.locator('option')).toHaveCount(2);
  await expect(selector).toHaveValue('1');

  const [v1Download] = await Promise.all([page.waitForEvent('download'), panel.getByTestId('download-label-revision').click()]);
  expect(v1Download.suggestedFilename()).toContain('scene-0061-job-41-v1-labels.json');
  const v1 = await downloadedJson(v1Download);
  const sample0 = 'smp-21-0';
  const sample1 = 'smp-21-1';
  expect(v1.version).toBe(1);
  expect(v1.results[sample0]).toEqual([]);

  await panel.getByLabel('수정 메모 (선택)').fill('같은 날 다시 검수');
  await panel.getByTestId('save-label-revision').click();
  await expect(selector.locator('option')).toHaveCount(3);
  await expect(selector).toHaveValue('2');
  await selector.selectOption('1');
  const [v1AgainDownload] = await Promise.all([page.waitForEvent('download'), panel.getByTestId('download-label-revision').click()]);
  const v1Again = await downloadedJson(v1AgainDownload);
  expect(v1Again.results[sample0]).toEqual([]);

  await selector.selectOption('0');
  const [v0Download] = await Promise.all([page.waitForEvent('download'), panel.getByTestId('download-label-revision').click()]);
  expect(v0Download.suggestedFilename()).toContain('scene-0061-job-41-v0-labels.json');
  const v0 = await downloadedJson(v0Download);
  expect(v0.results[sample0]).toHaveLength(1);
  expect(v0.results[sample1]).toEqual(v1Again.results[sample1]);

  await page.reload();
  await expect(page.locator('[data-status="COMPLETED"]')).toBeVisible({ timeout: 15_000 });
  await openTab(page, '자동 라벨링');
  const afterReload = page.getByTestId('label-revisions').getByTestId('revision-select');
  await expect(afterReload.locator('option')).toHaveCount(3);
  await expect(afterReload).toHaveValue('2');
  await afterReload.selectOption('0');
  await openTab(page, '객체');
  await expect(page.locator('.cam-tile g[data-source="VESPA"]')).toHaveCount(1);
  await openTab(page, '자동 라벨링');
  await page.getByTestId('label-revisions').getByTestId('revision-select').selectOption('1');
  await openTab(page, '객체');
  await expect(page.locator('.cam-tile g[data-source="VESPA"]')).toHaveCount(0);
});

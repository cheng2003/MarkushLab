import { test, expect } from '@playwright/test'
import { beginProvided, recognizeFormula, csvFile } from './fixtures/workspace-import.js'
import { createProject } from './fixtures/project.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Isolated workspace only')
const click = (page, name) => page.getByRole('button', { name, exact: true }).click()

test('构型按号分列，覆盖不等同于核完，跳过后各图和整批口径一致', async ({ page }, info) => {
  const { issues } = await beginProvided(page, info, 'ID,SMILES\n001,CC(Br)C#N\n002,C[C@H](Br)C#N\n')
  await recognizeFormula(page, 'CC([*:12])C#N')
  await click(page, '预览匹配结果')
  await click(page, '检查保存影响')
  const dialog = page.getByRole('dialog').last()
  await expect(dialog).toContainText('系统正文覆盖')
  const text = await dialog.innerText()
  expect.soft(text).toContain('未指定构型 1 条 · 001')
  expect.soft(text).toContain('保留，共 1 条 · 002')
  expect.soft(text).toContain('有疑点待核 1 条')
  expect.soft(text).toContain('范围未核完')
  if (text.includes('范围未核完')) {
    await dialog.getByText('范围未核完', { exact: true }).click()
    await expect(dialog).toContainText('未通过项')
  }
  await dialog.locator('.drawing-summary summary').filter({ hasText: '匹配明细' }).click()
  const breakdown = await dialog.locator('.drawing-breakdown p').allTextContents()
  expect.soft(breakdown).toContain('自动匹配 · 未指定构型（1）001')
  expect.soft(breakdown).toContain('自动匹配 · 保留原构型（1）002')
  await page.screenshot({ path: info.outputPath('preview.png') })
  await click(page, '批量提取取代基并建稿')
  await expect(page.locator('.ws-table')).toBeVisible()
  await click(page, '构型提醒范围')
  await page.getByLabel('选择构型 001').click()
  await click(page, '确认设置')
  for (const reload of [false, true]) {
    if (reload) await page.reload()
    await expect(page.getByText(/已跳过构型 1/).first()).toBeVisible()
    await click(page, '还原明细')
    await expect(dialog).toContainText('按输入行统计')
    const counts = await dialog.innerText()
    expect.soft(counts.match(/还原且无待核事项 1 · 已跳过构型 1 · 待核对 0/g) || []).toHaveLength(2)
    await page.screenshot({ path: info.outputPath(reload ? 'again.png' : 'saved.png') })
    await page.keyboard.press('Escape')
  }
  expect(issues).toEqual([])
})

test('导入异常指明新建项目路径，修正重导后仍能读取旧稿', async ({ page }, info) => {
  const { head, issues, root } = await beginProvided(
    page,
    info,
    'ID,SMILES\n001,COc1ccc(NC)cc1\n002,broken\n003,CCOc1ccc(NCC)cc1\n',
  )
  await recognizeFormula(page, '[*:1]Oc1ccc(N[*:2])cc1')
  await click(page, '预览匹配结果')
  await page.getByText('导入异常（1）', { exact: true }).click()
  const detail = page.locator('details.drawing-list[open]').filter({ hasText: '导入异常' })
  await expect(detail).toContainText('002 · SMILES 无法解析')
  const text = await detail.innerText()
  expect.soft(text).toContain('切换项目')
  expect.soft(text).toContain('新建项目')
  expect.soft(text).toContain('已保存稿件')
  await click(page, '检查保存影响')
  await click(page, '批量提取取代基并建稿（2 条）')
  await expect(page.locator('.ws-table')).toBeVisible()
  const saved = await head()
  expect(saved).toBeTruthy()
  const second = await createProject(page, '修正后重导')
  const receipt = page.waitForResponse((r) => r.url().endsWith('/imports?start=validate_only'))
  await page
    .getByLabel('导入清单')
    .setInputFiles(csvFile(['COc1ccc(NC)cc1', 'CCCOc1ccc(N)cc1', 'CCOc1ccc(NCC)cc1']))
  const response = await receipt
  expect(new URL(response.url()).pathname).toBe('/api/projects/' + second + '/imports')
  expect(response.ok()).toBeTruthy()
  await expect(page.getByRole('button', { name: '我已有通式', exact: true })).toBeVisible()
  expect(await head()).toBe(saved)
  expect((await page.request.get(root + '/revisions/' + saved)).ok()).toBeTruthy()
  expect(issues).toEqual([])
})

test('已核完的六个清单外结构与范围未核完分开，限定组合后重新核对', async ({ page }, info) => {
  const { issues, head } = await beginProvided(
    page,
    info,
    'ID,SMILES\nA,Fc1nc(Br)cc(OC)c1\nB,Fc1nc(Cl)cc(OCC)c1\nC,Fc1nc(I)cc(OCCC)c1\n',
  )
  await recognizeFormula(page, 'Fc1nc([*:12])cc([*:9])c1')
  await click(page, '预览匹配结果')
  await click(page, '检查保存影响')
  const dialog = page.getByRole('dialog', { name: '批量提取取代基' })
  const metric = dialog.locator('.drawing-metrics')
  const limit = dialog.getByRole('checkbox', { name: /限制变量组合/ })
  await expect(limit).not.toBeChecked()
  const before = await metric.innerText()
  expect.soft(before).toContain('范围已核完 · 有差异')
  expect.soft(before).not.toContain('范围未核完')
  if (before.includes('范围已核完 · 有差异')) {
    await metric.getByText('范围已核完 · 有差异', { exact: true }).click()
    await expect(metric).toContainText('清单外结构 6 个')
    await expect(metric).toContainText('未通过项')
  }
  await page.screenshot({ path: info.outputPath('expanded.png') })
  await limit.check()
  await expect(dialog).toContainText('6 → 0 个')
  expect.soft(await metric.innerText()).toContain('范围已核完 · 通过')
  await page.screenshot({ path: info.outputPath('restricted.png') })
  await limit.uncheck()
  await expect(dialog).not.toContainText('6 → 0 个')
  expect.soft(await metric.innerText()).toContain('范围已核完 · 有差异')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

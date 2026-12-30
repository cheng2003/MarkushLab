import { test, expect } from '@playwright/test'
import { importBatch, recognizeFormula, formulas } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Local simulated workspace only')

test('首次核对大批次先列少量异常，全表、搜索与手选位置保留', async ({ page }, info) => {
  // Independent Cartesian series, plus two exceptions at separate positions.
  const rows = ['C', 'CN(C)C', 'N#CC', 'CC(C)', 'C1CC1', 'C1CCC1', 'OCC', 'NCC', 'FCC', 'ClCC'].flatMap(
    (side) => ['', 'C', 'CC', 'CCC'].map((link) => side + link + 'Oc1ccc(F)cc1'),
  )
  rows.splice(17, 0, 'CC(=O)N')
  rows.push('CCc1ccccc1')
  const { issues, head, root } = await importBatch(page, info, rows)
  const click = (name) => page.getByRole('button', { name, exact: typeof name === 'string' }).click()
  await click('导入或粘贴通式')
  await recognizeFormula(page, formulas.single)
  await click('预览匹配结果')
  await click('全部工具')
  await expect(page.locator('.drawing-totals').first()).toBeVisible()
  const create = page.getByRole('button', { name: /^批量提取取代基并建稿/ })
  if (!(await create.isVisible())) await click('检查保存影响')
  const start = Date.now()
  await create.click()
  const table = page.getByRole('table', { name: '取代基结构矩阵' })
  await expect(table).toBeVisible()
  const body = table.locator('tbody tr')
  const initial = await body.count()
  const clicks = initial === 2 ? 0 : 1
  if (clicks) await click('异常与待核对 2')
  await expect(body).toHaveCount(2)
  console.log(JSON.stringify({ initial, clicks, untilQueueMs: Date.now() - start }))
  await expect(body.first()).toContainText('018')
  await expect(body.last()).toContainText('042')
  await page.screenshot({ path: info.outputPath('queue.png') })
  expect(clicks).toBe(0)
  const version = await head()
  await expect(page.locator('.ws-checkbar')).toContainText('40 / 42')
  await expect(page.getByRole('button', { name: '全部输入 42' })).toBeVisible()
  const input = page.getByLabel('核对编号', { exact: true })
  await input.fill('013')
  await input.press('Enter')
  await expect(body).toHaveCount(1)
  await expect(body).toHaveAttribute('aria-selected', 'true')
  await page.reload()
  await expect(input).toHaveValue('013')
  await expect(body).toHaveCount(1)
  await expect(body).toContainText('013')
  await click('清空筛选')
  await expect(body).toHaveCount(42)
  await click('异常与待核对 2')
  await expect(body).toHaveCount(2)
  await click('返回全部化合物')
  await expect(body).toHaveCount(42)
  // Inject UI-only change evidence into this synthetic revision. Reopening
  // must respect the previous full view until the user selects the queue.
  await page.route('**' + root + '/revisions/' + version, async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    const summary = data.job.result.drawing_summary
    summary.ownership_changes = [{ id: '004' }, { id: '011' }]
    summary.cut_changes = [{ id: '011' }]
    await route.fulfill({ response, json: data })
  })
  await page.reload()
  await expect(body).toHaveCount(42)
  await click('优先核对 4')
  await expect(body).toHaveCount(4)
  await expect(body.first()).toContainText('归属变化')
  await expect(body.nth(1)).toContainText('与常规切口不同')
  await expect(page.locator('.ws-checkbar')).toContainText('异常与待核对 2')
  await page.screenshot({ path: info.outputPath('delta-queue.png') })
  await click('全部输入 42')
  await expect(body).toHaveCount(42)
  expect(await head()).toBe(version)
  expect(issues).toEqual([])
})

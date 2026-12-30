import { test, expect } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'
import { openSavedDraft } from './fixtures/saved-draft.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Local synthetic input only')

test('同一列混排一原子缩写与连接基图，核对后重新打开正文仍一致', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  const { issues, head } = await beginProvided(
    page,
    info,
    'ID,SMILES\na,FCNC(=O)OC(Br)=CC#N\nb,FCN(C)C(=O)OCC(Br)=C(F)C#N\nc,FCOC(=O)NCC(Br)=C(C)C#N\n',
  )
  const click = (name) => page.getByRole('button', { name, exact: typeof name === 'string' }).click()
  await recognizeFormula(page, 'FC[*:4]C(=O)[*:9]C(Br)=[*:8]C#N')
  await click('预览匹配结果')
  await click('按编号查看')
  const preview = page.locator('.drawing-sample .drawing-terms')
  await expect(preview).toContainText('R4NH')
  await expect(preview).toContainText('R8CH')
  await expect(preview).toContainText('R9O')
  await expect(preview.getByRole('img')).toHaveCount(0)
  await page.screenshot({ path: info.outputPath('abbreviations.png') })
  await click('下一条')
  await expect(preview).toContainText('R4N(CH₃)')
  await expect(preview).toContainText('R8C(F)')
  await expect(preview.getByRole('img', { name: 'R9 取值图' })).toBeVisible()
  expect(await head()).toBeNull()
  if (!(await page.getByRole('button', { name: /^批量提取取代基并建稿/ }).isVisible()))
    await click('检查保存影响')
  await click(/^批量提取取代基并建稿/)
  const matrix = page.getByRole('table', { name: '取代基结构矩阵' })
  await expect(matrix).toBeVisible()
  const cell = (id, site) =>
    matrix.getByRole('button', { name: new RegExp('^核对 ' + id + ' ' + site + ' ') })
  for (const [id, site, value] of [
    ['a', 'R4', 'NH'],
    ['a', 'R8', 'CH'],
    ['a', 'R9', 'O'],
    ['b', 'R4', 'N(CH₃)'],
    ['b', 'R8', 'C(F)'],
    ['c', 'R8', 'C(CH₃)'],
  ]) {
    await expect(cell(id, site)).toHaveText(value)
    await expect(cell(id, site).locator('img')).toHaveCount(0)
  }
  await expect(cell('b', 'R9').locator('img')).toBeVisible()
  const width = (site) => cell('b', site).evaluate((button) => button.closest('td').offsetWidth)
  await click('筛选与显示')
  for (const scale of ['normal', 'large', 'small']) {
    await page.getByLabel('结构图大小').selectOption(scale)
    expect(await width('R9')).toBeGreaterThan(await width('R4'))
    expect(await matrix.locator('th').first().evaluate((th) => th.offsetWidth)).toBeLessThanOrEqual(96)
    expect(await width('R9')).toBeGreaterThan(await width('R8'))
  }
  await page.getByLabel('结构图大小').selectOption('normal')
  await page.screenshot({ path: info.outputPath('matrix.png') })
  const saved = await head()
  await cell('a', 'R9').click()
  await click('取代基汇总与去重')
  const gallery = page.locator('.ws-gallery .ws-value')
  await expect(gallery).toHaveCount(3)
  await expect(gallery.filter({ hasText: /^O$/ })).toHaveCount(1)
  await expect(gallery.locator('img')).toHaveCount(2)
  await page.reload()
  await openSavedDraft(page)
  await click('导出设置')
  await page.getByLabel('指定变量的实际取值', { exact: true }).check()
  const values = page.locator('.wd-paper .wd-literal')
  await expect(values.filter({ hasText: 'N(CH₃)' })).toHaveCount(1)
  await expect(values.filter({ hasText: 'C(F)' })).toHaveCount(1)
  await expect(values.locator('img')).toHaveCount(2)
  await page.screenshot({ path: info.outputPath('paper.png') })
  expect(await head()).toBe(saved)
  expect(issues).toEqual([])
})

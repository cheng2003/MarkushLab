import { test, expect } from '@playwright/test'
import { writeFile } from 'node:fs/promises'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'
import { downloadWord } from './fixtures/project.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Synthetic projects only')
const click = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' }).click()

test('限碳 X 位共同成环，交换后一张图分别保留两个编号的端向', async ({ page }, info) => {
  const { issues, root, head } = await beginProvided(
    page,
    info,
    'ID,SMILES\n203a,NC1(CCO1)C#N\n203b,NC1(CCO1)C#N\n',
  )
  await page.getByText('高级设置 · X 位取值与拆分要求', { exact: true }).click()
  await page.getByLabel('X 位取值', { exact: true }).fill('X1=C')
  await recognizeFormula(page, 'N[C:1]([*:4])([*:5])C#N')
  await click(page, '预览匹配结果')
  await expect(page.locator('.drawing-totals').first()).toBeVisible()
  const create = page.getByRole('button', { name: /^批量提取取代基并建稿/ })
  if (!(await create.isVisible())) await click(page, '检查保存影响')
  await create.click()
  const table = page.locator('.ws-table')
  await expect(table).toBeVisible()
  await expect(table.locator('thead th').filter({ hasText: 'X1' })).toHaveCount(1)
  expect(await table.locator('thead th').filter({ hasText: '共同成环' }).count()).toBe(1)
  await click(page, /^核对 203b R4、R5共同成环/)
  await click(page, /^交换 R4、R5/)
  await click(page, '确认并保存新版本')
  await expect(page.getByRole('button', { name: /^恢复默认 · 交换/ })).toBeVisible()
  await page.reload()
  for (const [id, left, right] of [
    ['203a', 3, 5],
    ['203b', 5, 3],
  ]) {
    await click(page, new RegExp('^核对 ' + id + ' R4、R5共同成环'))
    await expect(page.locator('.ws-inspector')).toContainText(
      '共享原子 2，R4 → 片段原子 ' + left + '、R5 → 片段原子 ' + right,
    )
    await page.screenshot({ path: info.outputPath(id + '.png') })
  }
  const response = await page.request.get(root + '/revisions/' + (await head()) + '/workspace/variables')
  expect(response.ok()).toBeTruthy()
  const packet = await response.json()
  await writeFile(info.outputPath('review.json'), JSON.stringify(packet, null, 2))
  expect(packet.variables.map((c) => c.key)).toEqual(['0/X1', '0/R4+R5'])
  expect(packet.variables[1].values.map((v) => v.ids)).toEqual([['203a', '203b']])
  await click(page, '取代基汇总与去重')
  await expect(page.locator('.ws-gallery section img')).toHaveCount(1)
  for (const [open, download, target] of [
    ['导出具体取代基', /^下载具体取代基 Word/, 'rings.docx'],
    ['导出 R4、R5共同成环 来源表', /^下载来源表 Word/, 'sources.docx'],
  ]) {
    await click(page, open)
    await expect(page.getByRole('dialog')).toContainText('待导出 1 个变量 · 1 种取值')
    await click(page, '选择全部变量')
    await expect(page.getByRole('dialog')).toContainText('待导出 2 个变量 · 2 种取值')
    const file = await downloadWord(page, page.getByRole('button', { name: download }))
    await file.saveAs(info.outputPath(target))
    await click(page, '返回核对')
  }
  expect(issues).toEqual([])
})

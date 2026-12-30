import { test, expect } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', '隔离合成批次')
for (const [label, extra, reason] of [
  ['另列系列', ['Fc1ccccc1', 'Clc1ccccc1'], '清单外组合 0 个'],
  ['原图补位', ['COc1ncc(Br)cc1Cl', 'COc1ncc(O)cc1C#N'], '清单外组合 6 个'],
]) {
  test('已知通式核对副本 · ' + label, async ({ page }, info) => {
    const csv = ['ID,SMILES', 'M0,COc1ncc(F)cc1', 'M1,' + extra[0], 'M2,' + extra[1]].join('\n')
    const { issues, head } = await beginProvided(page, info, csv)
    await recognizeFormula(page, 'COc1ncc([*:5])cc1')
    await page.getByRole('button', { name: '预览匹配结果', exact: true }).click()
    await page.getByRole('button', { name: '全部工具', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '匹配结果预览' })
    const report = dialog.locator('details[aria-label="本机分组核对"]')
    await report.locator('summary').first().click()
    await expect(report).toContainText(reason)
    await expect(report).toContainText('新增 M1、M2')
    await expect(report.getByRole('button')).toHaveCount(0)
    expect(await head()).toBeNull()
    await page.screenshot({ path: info.outputPath('review.png') })
    expect(issues).toEqual([])
  })
}

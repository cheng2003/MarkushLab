import { expect, test } from '@playwright/test'
import {
  beginProvided,
  compounds,
  csvFile,
  formulas,
  importBatch,
  recognizeFormula,
} from './fixtures/workspace-import.js'
import { openSavedDraft, openSavedDefinitions } from './fixtures/saved-draft.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Only use temporary local projects')

const button = (root, name) => root.getByRole('button', { name, exact: true })

async function action(root, name, primary = false) {
  const target = button(root, name)
  await expect(target).toBeVisible()
  await expect(target).toHaveCSS('font-size', '13px')
  await expect(target).toHaveCSS('border-radius', '8px')
  await expect(target).toHaveCSS('background-color', primary ? 'rgb(17, 107, 88)' : 'rgb(255, 255, 255)')
  const metrics = await target.evaluate((el) => ({
    height: el.offsetHeight,
    fits: el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1,
  }))
  expect(metrics, name).toEqual({ height: 38, fits: true })
  return target
}

test('同一选位操作跨导入、预览和选位页保持高度，主次与禁用状态可区分', async ({ page }, info) => {
  const { head, issues } = await beginProvided(page, info)
  const importDialog = page.getByRole('dialog', { name: '载入已有通式' })
  await expect(button(importDialog, '识别并预览')).toBeDisabled()
  await expect(button(importDialog, '识别并预览')).not.toHaveCSS('background-color', 'rgb(255, 255, 255)')
  await recognizeFormula(page, formulas.single)
  await page.mouse.move(1, 1)
  const sites = '设置可变连接位点'
  await action(importDialog, '先修改通式')
  await action(importDialog, sites)
  await (await action(importDialog, '预览匹配结果', true)).click()
  await page.mouse.move(1, 1)
  const preview = page.getByRole('dialog', { name: '匹配结果预览' })
  await action(preview, '回画布修改')
  await action(preview, '拆分设置')
  await preview.locator('.drawing-edit-bar').screenshot({ path: info.outputPath('preview-actions.png') })
  await (await action(preview, sites)).click()
  await page.mouse.move(1, 1)
  const panel = page.getByRole('region', { name: sites })
  await action(panel, '取消选位')
  await action(panel, '固定原位')
  await action(panel, '按固定位置匹配', true)
  await panel.screenshot({ path: info.outputPath('position-actions.png') })
  await button(panel, '取消选位').click()
  await expect(preview).toBeVisible()
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('三种设计模式和核对导出使用常规按钮，切到分层后样式不延续', async ({ page }, info) => {
  const { issues } = await importBatch(page, info)
  await page.mouse.move(1, 1)
  await action(page, '导入或粘贴通式', true)
  await action(page, '绘制通式')
  await button(page, '全自动生成').click()
  await page.mouse.move(1, 1)
  await action(page, '生成候选通式', true)
  await button(page, '从代表分子开始').click()
  const representative = page.getByRole('button', { name: /^比较代表分子 ·/ })
  await expect(representative).toHaveCSS('font-size', '13px')
  await expect(representative).toHaveCSS('min-height', '38px')
  await button(page, '我已有通式').click()
  await button(page, '导入或粘贴通式').click()
  await recognizeFormula(page, formulas.single)
  await button(page, '预览匹配结果').click()
  const save = button(page, '批量提取取代基并建稿')
  const check = button(page, '检查保存影响')
  await expect(save.or(check).first()).toBeVisible()
  if (!(await save.isVisible())) await check.click()
  await save.click()
  const bar = page.locator('.ws-checkbar')
  await page.mouse.move(0, 0)
  await expect(bar.locator('.v2-stats')).toContainText('8 / 8')
  await action(bar, '导出具体取代基', true)
  await action(bar, '导出取代基来源表')
  await action(page, '还原明细')
  await bar.screenshot({ path: info.outputPath('review-actions.png') })
  await page
    .getByRole('navigation', { name: '工作步骤' })
    .getByRole('button', { name: /通式设计/ })
    .click()
  await expect(button(page, '编辑当前通式')).toHaveCount(1)
  await openSavedDraft(page)
  await expect(page.locator('[data-stage-one] .wd-paper')).toBeVisible()
  await openSavedDefinitions(page)
  await expect(page.locator('[data-stage-one]')).toHaveCount(0)
  expect(issues).toEqual([])
})

test('鼠标悬停时主操作白字可读，异常提示保留警示色', async ({ page }, info) => {
  // A repeated structure with a separate ID, one rejected input, and one non-match.
  const rows = [...compounds.long.slice(0, 40), compounds.long[0], 'C1(CC', 'CCC(C)CO']
  const { issues, head } = await beginProvided(page, info, csvFile(rows).buffer)
  await recognizeFormula(page, formulas.single)
  const preview = button(page, '预览匹配结果')
  await preview.hover()
  await expect.soft(preview).toHaveCSS('color', 'rgb(255, 255, 255)', { timeout: 1500 })
  await expect(preview).toHaveCSS('background-color', 'rgb(10, 81, 67)')
  await preview.click()
  await button(page, '全部工具').click()
  const warning = button(page, '导入异常 1 条')
  await warning.hover()
  await expect(warning).toHaveCSS('color', 'rgb(147, 72, 23)', { timeout: 1500 })
  await expect(warning).toHaveCSS('background-color', 'rgb(255, 249, 236)')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('窄窗口通式操作可换行，按钮不互相遮挡，选位图保留原子命中区', async ({ page }, info) => {
  await page.setViewportSize({ width: 420, height: 820 })
  const { issues, head } = await beginProvided(page, info)
  await recognizeFormula(page, formulas.single)
  await page.mouse.move(0, 0)
  const dialog = page.getByRole('dialog', { name: '载入已有通式' })
  for (const label of ['先修改通式', '预览匹配结果', '设置可变连接位点']) {
    const target = await action(dialog, label, label === '预览匹配结果')
    await target.scrollIntoViewIfNeeded()
    await target.click({ trial: true })
    const rect = await target.boundingBox()
    expect(rect.x).toBeGreaterThanOrEqual(0)
    expect(rect.x + rect.width).toBeLessThanOrEqual(420)
    await page.mouse.move(0, 0)
  }
  await button(dialog, '设置可变连接位点').click()
  const panel = page.getByRole('region', { name: '设置可变连接位点' })
  const point = panel.locator('.attachment-point:not(.origin)').first()
  await expect(point).toBeVisible()
  await point.click()
  await expect(point).toHaveAttribute('aria-pressed', 'true')
  await page.mouse.move(0, 0)
  await action(panel, '按所选位置匹配全部化合物', true)
  await (await action(panel, '取消选位')).click()
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

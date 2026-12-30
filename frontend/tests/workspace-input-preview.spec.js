import { expect, test } from '@playwright/test'
import { compounds, importBatch } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Isolated workspace only')

test('输入清单放大原始结构，保留代表分子、原行和筛选', async ({ page }, info) => {
  const { issues } = await importBatch(page, info, [
    ...compounds.complete,
    'OC1CCCCC1',
    'C1CC1',
    'CC(N)C(=O)O',
    'bad',
  ])
  await page
    .getByRole('navigation', { name: '工作步骤' })
    .getByRole('button', { name: /输入清单/ })
    .click()
  const list = page.locator('.v2-inputs')
  const selected = list.getByRole('radio', { name: '002' })
  await selected.check()
  const missing = list.getByRole('row').filter({ hasText: '012' })
  await expect(missing.getByText('结构待确认')).toBeVisible()
  await expect(missing.getByRole('button')).toHaveCount(0)
  const thumbnail = list.getByRole('img', { name: '输入 011', exact: true })
  await thumbnail.scrollIntoViewIfNeeded()
  await thumbnail.evaluate((img) => img.decode())
  await page.screenshot({ path: info.outputPath('inputs.png') })
  expect((await thumbnail.boundingBox()).height).toBeGreaterThanOrEqual(90)
  const trigger = list.getByRole('button', { name: /放大.*011/ })
  const scrollTop = () => list.locator('.v2-scroll').evaluate((node) => node.scrollTop)
  const before = await scrollTop()
  expect(before).toBeGreaterThan(0)
  await thumbnail.click()
  const dialog = page.getByRole('dialog', { name: /原始结构.*011/ })
  const image = dialog.getByRole('img')
  await expect(image).toHaveAttribute('src', await thumbnail.getAttribute('src'))
  await image.evaluate((img) => img.decode())
  expect((await image.boundingBox()).height).toBeGreaterThan(300)
  await page.screenshot({ path: info.outputPath('preview.png') })
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(trigger).toBeFocused()
  expect(await scrollTop()).toBe(before)
  await expect(selected).toBeChecked()

  await page.setViewportSize({ width: 390, height: 760 })
  const search = list.getByRole('searchbox')
  await search.fill('011')
  await trigger.press('Enter')
  await expect(dialog).toBeVisible()
  await image.evaluate((img) => img.decode())
  const box = await dialog.boundingBox()
  expect(box.x).toBeGreaterThanOrEqual(0)
  expect(box.x + box.width).toBeLessThanOrEqual(390)
  expect((await image.boundingBox()).width).toBeGreaterThan(280)
  await page.screenshot({ path: info.outputPath('narrow-preview.png') })
  await dialog.getByRole('button', { name: '关闭' }).click()
  await expect(trigger).toBeFocused()
  await expect(search).toHaveValue('011')
  await list.getByRole('button', { name: '清除筛选' }).click()
  await expect(selected).toBeChecked()
  expect(issues).toEqual([])
})

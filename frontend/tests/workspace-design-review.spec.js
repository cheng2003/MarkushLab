import { test, expect } from '@playwright/test'
import { importBatch } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Isolated workspace only')
test.use({ viewport: { width: 1366, height: 768 } })

const button = (root, name) => root.getByRole('button', { name, exact: true })
const records = ['COc1ccc(F)cc1', 'CCOc1ccc(F)cc1', 'CCCOc1ccc(F)cc1', 'bad']

async function checkReview(page) {
  const review = page.locator('details[aria-label="本机分组核对"]')
  await expect(review).toBeVisible({ timeout: 45000 })
  await expect(review).not.toHaveAttribute('open', '')
  await review.locator(':scope > summary').click()
  const invalid = review.locator('details').filter({ hasText: '输入需修正' })
  await invalid.locator('summary').click()
  await expect(invalid.locator('p')).toHaveText('004')
  await expect(review.getByRole('button')).toHaveCount(0)
}

test('代表分子试算只在原有区域提供整批核对，返回调整后隐藏', async ({ page }, info) => {
  const { head, issues } = await importBatch(page, info, records)
  await button(page, '从代表分子开始').click()
  await button(page, '比较代表分子 · 3').click()
  const trial = page.waitForResponse((r) => r.url().endsWith('/representatives/try'))
  await button(page, '生成变量建议').click()
  const response = await trial
  expect(response.ok()).toBeTruthy()
  expect(await response.request().headerValue('x-markush-preview')).toMatch(/^[0-9a-f]{32}$/)
  await checkReview(page)
  const choices = page.locator('.rv-choice button[aria-pressed]')
  await expect(choices.nth(1)).toBeVisible()
  const names = await choices.allTextContents()
  await choices.nth(1).click()
  await expect(choices.nth(1)).toHaveAttribute('aria-pressed', 'true')
  await expect(choices).toHaveText(names)
  await expect(page.getByRole('button', { name: /略过此项|显示已略过/ })).toHaveCount(0)
  await choices.first().click()
  await button(page, '返回调整母核').click()
  await expect(page.locator('details[aria-label="本机分组核对"]')).toHaveCount(0)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('初始单图和系列分组都逐条解释异常且不自动写稿', async ({ page }, info) => {
  const { head, issues } = await importBatch(page, info, records)
  await button(page, '全自动生成').click()
  await button(page, '生成候选通式').click()

  await expect(page.locator('.ds-single[aria-pressed=true]')).toBeVisible({ timeout: 45000 })
  await checkReview(page)
  await page.getByRole('radio', { name: '系列分组', exact: true }).check()

  await expect(button(page, '核对整套分组')).toBeVisible({ timeout: 45000 })
  await checkReview(page)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

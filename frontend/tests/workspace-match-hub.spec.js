import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

const csv = [
  'ID,SMILES',
  'p0,F[C@H]1CC[C@@H](OCCN)CC1',
  'p1,F[C@H]1CC[C@@H](OCN)CC1',
  'p2,IC1CCC(Cl)CC1',
  'p3,F[C@H]1CC[C@@H](OCCN)CC1',
].join('\n')
const button = (area, name) => area.getByRole('button', { name, exact: typeof name === 'string' })
async function start(page, info, input = csv, singleTask = false) {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  const ctx = await beginProvided(page, info, input)
  await recognizeFormula(page, 'FC1CCC([*:9]C[*:8])CC1')
  await button(page, '预览匹配结果').click()
  if (singleTask) await button(page, '查看总览').click()
  const hub = page.getByRole('region', { name: '匹配总览' })
  await expect(hub).toBeVisible({ timeout: 12000 })
  return { ...ctx, hub }
}

test('只有自动匹配时可直接核对，排除后不算作结构失败', async ({ page }, info) => {
  const { hub, head, issues } = await start(page, info, 'ID,SMILES\np1,F[C@H]1CC[C@@H](OCN)CC1', true)
  await expect(hub).toContainText('自动匹配 1 个')
  await expect(button(hub, '检查保存影响')).toBeVisible()
  await expect(button(hub, '查看原因')).toHaveCount(0)
  await button(page, '全部工具').click()
  await button(page, '按编号查看').click()
  await button(page, /本通式不采用此分子/).click()
  await button(page, '查看总览').click()
  await expect(hub).toContainText('本图排除 1 个')
  await expect(hub).not.toContainText('未匹配')
  await expect(button(page, '检查保存影响')).toHaveCount(0)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('只有未匹配时总览直接指向原因，可按编号切换且不提供建稿', async ({ page }, info) => {
  const { hub, head, issues } = await start(
    page,
    info,
    'ID,SMILES\np2,IC1CCC(Cl)CC1\np4,BrC1CCC(Cl)CC1',
    true,
  )
  await expect(hub).toContainText('未匹配 2 个')
  await expect(button(page, '检查保存影响')).toHaveCount(0)
  await button(hub, '核对原因').click()
  await page.getByLabel('选择对照分子').selectOption('1')
  await expect(page.getByAltText('待核对原分子 p4')).toBeVisible()
  await button(page, '上一条').click()
  await expect(page.getByAltText('待核对原分子 p2')).toBeVisible()
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('混合结果先看总览，查原因和看结果均不改稿，逐个选择可返回改选', async ({ page }, info) => {
  const { hub, head, issues } = await start(page, info)
  await expect(hub).toContainText('自动匹配 1 个')
  await expect(hub).toContainText('待选拆法 2 个')
  await expect(hub).toContainText('未匹配 1 个')
  await page.setViewportSize({ width: 1080, height: 610 })
  await expect(button(hub, '开始核对')).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: info.outputPath('home.png') })
  await button(hub, '查看原因').press('Enter')
  await expect(page.getByRole('region', { name: '按原因核对' })).toContainText('固定结构不符')
  await expect(page.getByAltText('待核对通式')).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: info.outputPath('reason.png') })
  await button(page, '返回总览').click()
  await button(hub, '查看结果').click()
  await expect(page.getByRole('region', { name: '已确定的拆分' })).toContainText('p1')
  await button(page, '返回总览').click()
  await button(hub, '开始核对').click()
  const guide = page.getByRole('region', { name: '逐个确认拆分' })
  await expect(guide).toContainText('p0')
  await page.screenshot({ path: info.outputPath('pick.png') })
  await button(guide, '看通式位置').click()
  await expect(guide.getByAltText('拆分对照通式')).toBeVisible()
  await button(guide, '看原分子').click()
  await button(guide, /采用拆分方式 1/).click()
  await expect(guide.locator('select').first()).toHaveValue('p3')
  await button(page, '返回总览').click()
  await expect(hub).toContainText('待选拆法 1 个')
  await button(hub, '开始核对').click()
  await button(guide, '上一个').click()
  await expect(button(guide, /采用拆分方式 1/)).toHaveAttribute('aria-pressed', 'true')
  await button(guide, /采用拆分方式 2/).click()
  await button(guide, /采用拆分方式 1/).click()
  await expect(hub).toContainText('已选拆法 2 个')
  await expect(button(hub, '开始核对')).toHaveCount(0)
  await button(page, '全部工具').click()
  await expect(page.locator('.drawing-footer')).toContainText('拟采用 3 条')
  await button(page, '查看总览').click()
  await button(hub, '查看选择').click()
  await expect(button(guide, /采用拆分方式 2/)).toHaveAttribute('aria-pressed', 'true')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('只核对部分编号时可检查保存影响并返回，不替待选行作决定', async ({ page }, info) => {
  const { hub, head, issues } = await start(page, info)
  await button(page, '检查保存影响').click()
  const confirm = page.getByRole('dialog', { name: '批量提取取代基' })
  await expect(confirm).toContainText('未采用的编号仍保留在清单中')
  await button(confirm, /继续选择拆分方式/).click()
  await expect(page.getByRole('region', { name: '逐个确认拆分' })).toContainText('还需确认 2 个')
  await button(page, '返回总览').click()
  await expect(hub).toContainText('自动匹配 1 个')
  await expect(hub).toContainText('待选拆法 2 个')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

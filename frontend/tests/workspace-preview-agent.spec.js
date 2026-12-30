import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

const core = 'CCOc1cc(F)c([*:2])cc1'
const two = ['CCOc1cc(F)c(Cl)cc1', 'CCOc1nc(F)c(Br)cc1']
const cut = 'O=C1CCCCN1c1cc([*:17][*:4][*:33])ccc1Cl'
const rows = [
  'OCCc2ccccc2',
  'OCCCc2ccc(C)cc2',
  'OCCCCc2ccc(F)cc2',
  'OCCc2ccc(Cl)cc2',
  'NCCc2ccccc2',
  'OCCOCCc2ccccc2',
  'NCCc2ccc(F)cc2',
  'NCCc2ccc(Cl)cc2',
].map((t) => 'O=C1CCCCN1c1cc(' + t + ')ccc1Cl')
const button = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' })
const agent = (page) => page.getByRole('region', { name: '整批处理建议' })
async function start(page, info, formula, smiles) {
  const csv = ['ID,SMILES', ...smiles.map((s, i) => 'T' + i + ',' + s)].join('\n')
  const ctx = await beginProvided(page, info, csv)
  const bar = page.locator('.v2-design-bar')
  await expect(bar).toBeVisible()
  await expect(bar.getByRole('checkbox')).toHaveCount(0)
  await expect(bar).not.toContainText(/允许本批自动分析|WorkBuddy/)
  await recognizeFormula(page, formula)
  await button(page, '预览匹配结果').click()
  return ctx
}

test('预览后自动对照多组，填入和撤销只改变本次预览', async ({ page }, info) => {
  const requests = []
  page.on('request', (r) => {
    if (r.url().endsWith('/drawing/agent')) requests.push(r.postDataJSON())
  })
  const { issues, head } = await start(page, info, cut, rows)
  const panel = agent(page)
  await expect(panel).toContainText(/可按 [2-9] 组确认/)
  await expect(panel).toContainText('仅本机排序 · 未调用 AI')
  expect(requests).toHaveLength(1)
  expect(requests[0]).toMatchObject({ use_model: false, consent: false })
  await panel.getByText('对照各组拆法').click()
  await panel.locator('.agent-compare details summary').first().click()
  await expect(panel.getByRole('region', { name: '同一分子的分配结果对比' })).toBeVisible()
  await panel.locator('img').evaluateAll((images) => Promise.all(images.map((img) => img.decode())))
  await expect(panel.getByAltText(/的切口对照/).first()).toBeVisible()
  await page.screenshot({ path: info.outputPath('recommend.png') })
  await panel
    .getByRole('button', { name: /查看方案/ })
    .nth(1)
    .click()
  await expect(panel).toContainText('整批填入仍按原推荐')
  await button(panel, /填入全部推荐拆法/).click()
  await expect(button(panel, /填入全部推荐拆法/)).toHaveCount(0)
  if (await panel.count()) await expect(panel).toContainText('得分相同')
  await expect(button(page, '撤销批填，保留手选')).toBeVisible()
  expect(await head()).toBeNull()
  await button(page, '撤销批填，保留手选').click()
  await expect(button(panel, /填入全部推荐拆法/)).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('变更环内原子前显示整批影响，试图后可返回原通式', async ({ page }, info) => {
  const { head, issues } = await start(page, info, core, two)
  const area = agent(page)
  await expect(area).toContainText('本机修图候选 · 试算不保存')
  await area.locator('summary').filter({ hasText: 'X1' }).first().click()
  await expect(area).toContainText('原匹配丢失 0 条')
  await expect(area).toContainText('试算图 · 自动 2 条')
  await expect(area).toContainText('清单外组合 2 个')
  await page.screenshot({ path: info.outputPath('repair.png') })
  await button(area, '试用这张图').click()
  await expect(button(page, '返回原通式')).toBeVisible()
  await button(page, '返回原通式').click()
  await expect(area).toContainText('X1')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('整批已有唯一拆法时不启动额外分析', async ({ page }, info) => {
  const requests = []
  page.on('request', (r) => {
    if (r.url().endsWith('/drawing/agent')) requests.push(r.url())
  })
  const { head, issues } = await start(page, info, core, [two[0]])
  await expect(button(page, /建稿并核对取代基|批量提取取代基并建稿/).first()).toBeVisible()
  expect(requests).toEqual([])
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('不同的原子定位留给人工确认，同时保留修图和未匹配原因', async ({ page }, info) => {
  const { issues, head } = await start(page, info, core, [...two, 'CCOc1cc(F)c(COc2c(F)cc(OCC)cc2)cc1'])
  const hub = page.getByRole('region', { name: '匹配总览' })
  await expect(hub).toContainText('待选拆法 1 个')
  await expect(hub).toContainText('未匹配 1 个')
  await expect(agent(hub)).toContainText('X1')
  await expect(button(hub, /填入.*推荐拆法/)).toHaveCount(0)
  await button(hub, '查看原因').click()
  await expect(page.getByRole('region', { name: '按原因核对' })).toBeVisible()
  await button(page, '返回总览').click()
  await expect(agent(hub)).toContainText('X1')
  await expect(button(hub, '开始核对')).toBeVisible()
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('切换总览不重复请求，支持查看原因、按组填入并撤销', async ({ page }, info) => {
  const requests = []
  page.on('request', (r) => {
    if (r.url().endsWith('/drawing/agent')) requests.push(r.postDataJSON())
  })
  const { issues, head } = await start(page, info, cut, [...rows.slice(-2), 'C1CCCCC1'])
  const hub = page.getByRole('region', { name: '匹配总览' })
  await expect(hub).toContainText('待选拆法 2 个')
  await expect(hub).toContainText('未匹配 1 个')
  await expect(agent(hub)).toContainText('可按 1 组')
  await page.screenshot({ path: info.outputPath('hub.png') })
  await button(hub, '查看原因').click()
  await button(page, '返回总览').click()
  await button(hub, /填入推荐拆法/).click()
  await expect(hub).toContainText('已选拆法 2 个')
  await button(page, '撤销批填，保留手选').click()
  await expect(hub).toContainText('待选拆法 2 个')
  await expect(button(hub, /填入推荐拆法/)).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('人工改选先于建议返回，旧回复不能填入新选择', async ({ page }, info) => {
  let release
  const gate = new Promise((resolve) => {
    release = resolve
  })
  let finish
  const ended = new Promise((resolve) => {
    finish = resolve
  })
  await page.route('**/drawing/agent', async (route) => {
    const response = await route.fetch()
    await gate
    try {
      await route.fulfill({ response })
    } catch {
      /* cancellation is expected */
    } finally {
      finish()
    }
  })
  const started = page.waitForRequest('**/drawing/agent')
  const { head, issues } = await start(page, info, core, [...two, 'CCOc1cc(F)c(COc2c(F)cc(OCC)cc2)cc1'])
  await started
  const hub = page.getByRole('region', { name: '匹配总览' })
  await button(hub, '开始核对').click()
  await button(page.getByRole('region', { name: '逐个确认拆分' }), /采用拆分方式 1/).click()
  release()
  await ended
  await expect(hub).toContainText('已选拆法 1 个')
  await expect(agent(page)).toHaveCount(0)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('等待建议时往返保存检查，保留原只读请求且不重复发送', async ({ page }, info) => {
  let release
  const gate = new Promise((resolve) => {
    release = resolve
  })
  let calls = 0
  await page.route('**/drawing/agent', async (route) => {
    calls++
    const response = await route.fetch()
    await gate
    await route.fulfill({ response })
  })
  const started = page.waitForRequest('**/drawing/agent')
  const { head, issues } = await start(page, info, core, [...two, 'CCOc1cc(F)c(COc2c(F)cc(OCC)cc2)cc1'])
  await started
  await button(page, '检查保存影响').click()
  const dialog = page.getByRole('dialog', { name: '批量提取取代基' })
  await button(dialog, /继续选择拆分方式/).click()
  await button(page, '返回总览').click()
  release()
  await expect(agent(page)).toContainText('X1')
  expect(calls).toBe(1)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

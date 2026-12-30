import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

const equivalent = [
  'ID,SMILES',
  'A01,F[C@H]1CC[C@@H](Cl)CC1',
  'B01,BrC1CCC(Cl)CC1',
  'A02,Cl[C@H]1CC[C@@H](F)CC1',
  'D01,F[C@H]1C[C@@H](Cl)CC1',
  'C01,FC1COC(Cl)CC1',
].join('\n')
// The N-methyl branches leave both ring mappings open for review.
// The separate chain leading to Br supplies the C1-C3 control.
const csv = [
  'ID,SMILES',
  'A01,F[C@H]1N(C)[C@@](Cl)(CBr)N1C',
  'B01,IC1N(C)C(Cl)(CBr)N1C',
  'A02,Cl[C@]1(CBr)N(C)[C@@H](F)N1C',
  'D01,F[C@H]1C[C@@](Cl)(CBr)N1C',
  'C01,FC1N(C)C(Cl)(COBr)N1C',
].join('\n')
const formula = 'FC1[*:8]C(Cl)([C1-C3]Br)N1C'
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' })
const masks = (target) =>
  target
    .locator('.ws-overlay circle')
    .evaluateAll((nodes) => nodes.map((node) => Number(node.dataset.atom)).sort())

async function start(page, info, input = csv, core = formula, mixed = false) {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  const ctx = await beginProvided(page, info, input)
  await recognizeFormula(page, core)
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const reasons = page.getByRole('region', { name: '按原因核对' })
  await expect(reasons).toBeVisible()
  return { ...ctx, reasons }
}

test('等价环路径不再要求二选一，可查编号并保留其他失败原因', async ({ page }, info) => {
  const { reasons, head, issues } = await start(page, info, equivalent, 'FC1[C1-C3]C(Cl)CC1')
  await expect(page.locator('.drawing-footer')).toContainText('本图拟采用 3 / 5')
  await expect(button(reasons, /可还原，归属待核/)).toHaveCount(0)
  await expect(button(reasons, /固定结构不符.*1 条/)).toBeVisible()
  await expect(button(reasons, /碳链条件不符.*1 条/)).toBeVisible()
  const summary = page.locator('summary').filter({ hasText: '环上两种对应方式等价' })
  await expect(summary).toBeVisible()
  await expect(summary).toContainText('2 条')
  await summary.click()
  const notice = summary.locator('..')
  await expect(notice).toContainText('已按原分子保留构型')
  await expect(notice).toContainText('A01、A02')
  await expect(notice).not.toContainText('D01')
  await expect(notice).not.toContainText('还需确认')
  await page.screenshot({ path: info.outputPath('equivalent.png') })
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('合并等价环路径后，其他位点有不同的拆分方式仍需选择', async ({ page }, info) => {
  const input = 'ID,SMILES\nA03,F[C@H]1CC[C@@H](OCCN)CC1\nB02,IC1CCC(Cl)CC1'
  const { reasons, head, issues } = await start(page, info, input, 'FC1CCC([*:9]C[*:8])CC1', true)
  await expect(button(reasons, /固定结构不符.*1 条/)).toBeVisible()
  await expect(page.locator('.drawing-totals')).toContainText('待选拆分方式 1 条')
  const notice = page.locator('.match-equivalent')
  await notice.locator('summary').click()
  await expect(notice).toContainText('A03 还需确认其他位置的归属或拆分方式')
  await expect(notice).not.toContainText('B02')
  await page.screenshot({ path: info.outputPath('choose.png') })
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('已有通式按未采用原因直接对照，两种原子来源只切换高亮', async ({ page }, info) => {
  const { reasons, head, issues } = await start(page, info)
  await expect(page.getByText(/环上两种对应方式等价/)).toHaveCount(0)
  await expect(button(reasons, /可还原，归属待核.*2 条/)).toHaveAttribute('aria-pressed', 'true')
  await expect(button(reasons, /固定结构不符.*1 条/)).toBeVisible()
  await expect(button(reasons, /碳链条件不符.*1 条/)).toBeVisible()
  await expect(page.locator('.drawing-footer')).toContainText('本图拟采用 1 / 5')
  const pair = reasons.locator('.preview-pair')
  await expect(pair.getByAltText('待核对原分子 A01')).toBeVisible()
  await expect(pair.getByAltText('待核对通式')).toBeVisible()
  const first = pair.locator('> div').first()
  const marks = await masks(first)
  expect(marks).toHaveLength(2)
  expect((await masks(pair.locator('> div').last())).length).toBeGreaterThan(0)
  const calls = []
  page.on('request', (r) => {
    if (/\/drawing(?:\/(?:apply|preview|draft))?$/.test(r.url()) && r.method() === 'POST') calls.push(r.url())
  })
  await button(reasons, '对应 2').click()
  await expect(button(reasons, '对应 2')).toHaveAttribute('aria-pressed', 'true')
  expect(await masks(first)).not.toEqual(marks)
  await page.screenshot({ path: info.outputPath('ring.png') })
  await button(reasons, '下一条').click()
  await expect(pair.getByAltText('待核对原分子 A02')).toBeVisible()
  await expect(button(reasons, '对应 1')).toHaveAttribute('aria-pressed', 'true')
  await button(reasons, /固定结构不符/).click()
  await expect(pair.getByAltText('待核对原分子 B01')).toBeVisible()
  await expect(button(reasons, '对应 1')).toHaveCount(0)
  expect((await masks(pair.locator('> div').last())).length).toBeGreaterThan(0)
  await button(reasons, /碳链条件不符/).click()
  await expect(pair.getByAltText('待核对原分子 C01')).toBeVisible()
  await expect(reasons).toContainText('C1-C3')
  await page.setViewportSize({ width: 420, height: 810 })
  await expect(reasons).toBeVisible()
  expect(await reasons.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await button(reasons, /碳链条件不符/).click()
  const footer = await page.locator('.drawing-footer').boundingBox()
  const panels = await pair.boundingBox()
  expect(panels.y + panels.height).toBeLessThanOrEqual(footer.y)
  await page.screenshot({ path: info.outputPath('chain-mobile.png') })
  expect(calls).toEqual([])
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('限定构型留在本机整批试算，可核对新增、失去、仍待核的编号并返回原图', async ({ page }, info) => {
  const { reasons, head, issues } = await start(page, info)
  const probe = button(reasons, '按此构型试算整批')
  await expect(probe).toBeVisible()
  await expect(reasons).toContainText('可能缩小范围')
  const requests = []
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/drawing')) requests.push(r.postDataJSON())
  })
  await button(reasons, '对应 2').click()
  await probe.click()
  const delta = page.getByRole('region', { name: '本机试算影响' })
  await expect(delta).toBeVisible()
  await expect(delta).toContainText('新增候选')
  await expect(delta).toContainText('失去候选 1 条')
  await delta.locator('summary').filter({ hasText: '失去候选' }).click()
  await expect(delta.locator('p').filter({ hasText: 'D01' })).toBeVisible()
  await expect(delta).toContainText('仍待核')
  await delta.locator('summary').filter({ hasText: '新增候选' }).click()
  await expect(delta.locator('p').filter({ hasText: 'A01' })).toBeVisible()
  await expect(delta).toContainText('B01')
  await expect(delta).toContainText('C01')
  await expect(probe).toHaveCount(0)
  expect(await head()).toBeNull()
  await page.screenshot({ path: info.outputPath('probe.png') })
  await button(page, '返回原通式').click()
  await expect(delta).toHaveCount(0)
  await expect(probe).toBeVisible()
  await expect(reasons.getByAltText('待核对原分子 A01')).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(requests[0].core).toContain('@')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('同一未匹配状态下保留全部编号，键型与固定部分可单独核对', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  const { head, issues } = await beginProvided(page, info, 'ID,SMILES\nfirst,c1ccccc1\nsecond,NCO\nthird,OCN')
  await recognizeFormula(page, 'C1=C[*:1]1')
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const reasons = page.getByRole('region', { name: '按原因核对' })
  const labels = reasons.locator('.network-grid b')
  await expect(labels).toHaveText(['first', 'second', 'third'])
  await expect(reasons).toContainText('芳香性')
  await button(reasons, '下一条').click()
  await expect(reasons).toContainText('找不到这段完整的固定结构')
  await button(reasons, /需核对键型.*1 条/).click()
  await expect(labels).toHaveText(['first'])
  await button(reasons, /全部编号.*3 条/).click()
  await expect(labels).toHaveText(['first', 'second', 'third'])
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('编号搜索无结果后可以从单一原因恢复到全部异常', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  const inputs = [csv, 'B02,NCO', 'B03,NCC', 'B04,CCC'].join('\n')
  const { head, issues } = await beginProvided(page, info, inputs)
  await recognizeFormula(page, formula)
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const reasons = page.getByRole('region', { name: '按原因核对' })
  await button(reasons, /碳链条件不符/).click()
  await reasons.getByRole('searchbox', { name: '定位异常编号' }).fill('absent')
  await button(reasons, '查看全部异常').click()
  await expect(button(reasons, /全部编号.*7 条/)).toHaveAttribute('aria-pressed', 'true')
  await button(reasons, /继续查看/).click()
  await expect(reasons.locator('.network-grid b')).toHaveText([
    'A01',
    'B01',
    'A02',
    'C01',
    'B02',
    'B03',
    'B04',
  ])
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('只有片段核对信息时先看未匹配原因，仍可展开核对来源', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  const { head, issues } = await beginProvided(page, info, 'ID,SMILES\n001,CCC\n002,FCC#N')
  await recognizeFormula(page, 'FC([*:4])C#N')
  // Simulate an extraction index that can display the source but has no safe cut.
  await page.route('**/drawing/fragment-choices', async (route) => {
    const response = await route.fetch()
    const book = await response.json()
    book.fragments = []
    for (const fragment of book.gallery) for (const row of fragment.rows) row.state = 'review'
    await route.fulfill({ response, json: book })
  })
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const panel = page.getByRole('region', { name: '按完整片段选择' })
  const toggle = button(panel, '按完整片段选择')
  await expect(panel).toContainText('没有可选切口')
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByAltText('待核对原分子 001')).toBeVisible()
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(panel.locator('.fc-thumb')).toHaveCount(1)
  await expect(panel.locator('.fc-thumb')).toContainText('待核对')
  await expect(panel.getByRole('button', { name: /^(应用|选择)此切口/ })).toHaveCount(0)
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

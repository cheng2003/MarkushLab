import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Isolated local projects only')
const btn = (scope, name) => scope.getByRole('button', { name, exact: true })
const dialog = (page, name) => page.getByRole('dialog', { name, exact: true })
const picker = (page) => page.getByRole('region', { name: '设置可变连接位点' })
const formula = 'Fc1ccccc1[*:37]c2ccc(Cl)cc2'
const csv = 'ID,SMILES\nA,Fc1ccccc1COc2ccc(Cl)cc2\nB,Fc1cccc(OCc2ccc(Cl)cc2)c1'

async function start(page, info) {
  const data = await beginProvided(page, info, csv)
  await recognizeFormula(page, formula)
  const posts = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (
      request.method() === 'POST' &&
      (/\/drawing(?:\/(?:assist|compare|draft|lesson))?$/.test(path) || path.endsWith('/revisions'))
    )
      posts.push(path)
  })
  return { ...data, posts }
}

async function choose(page, scope) {
  await btn(scope, '设置可变连接位点').click()
  await picker(page)
    .getByRole('button', { name: /选中本环/ })
    .click()
  await expect(btn(picker(page), '按所选位置匹配全部化合物')).toBeEnabled()
}

test('导入通式取消选位回识别结果，保留输入和偏好，不提交匹配', async ({ page }, info) => {
  const { issues, head, posts } = await start(page, info)
  const intake = dialog(page, '载入已有通式')
  await intake.getByText('高级设置 · X 位取值与拆分要求').click()
  await intake.getByLabel('拆分要求（选填）').fill('保留现有编号')
  for (const escape of [false, true]) {
    await choose(page, intake)
    if (escape) await page.keyboard.press('Escape')
    else await btn(picker(page), '取消选位').click()
    await expect(intake).toBeVisible()
    await expect(intake.getByLabel('粘贴通式文本')).toHaveValue(formula)
    await expect(intake.getByLabel('拆分要求（选填）')).toBeVisible()
    await expect(intake.getByLabel('拆分要求（选填）')).toHaveValue('保留现有编号')
    await expect(btn(intake, '预览匹配结果')).toBeEnabled()
    await expect(page.getByRole('dialog')).toHaveCount(1)
  }
  expect(posts).toEqual([])
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('预览中回画布，选位提交遭拒后取消仍能编辑并回到原预览', async ({ page }, info) => {
  const { head, posts, issues } = await start(page, info)
  await btn(page, '预览匹配结果').click()
  await btn(page, '全部工具').click()
  const preview = dialog(page, '匹配结果预览')
  await expect(preview.locator('.drawing-totals')).toBeVisible()
  const text = await preview.locator('.drawing-totals').textContent()
  await btn(preview, '回画布修改').click()
  const canvas = dialog(page, '绘制整批通式')
  await expect(btn(canvas, '设置可变连接位点')).toBeEnabled({ timeout: 35000 })
  await btn(canvas, '通过 SMILES 载入结构').click()
  const edited = 'Fc1ccccc1[*:5]'
  const input = canvas.getByLabel('结构 SMILES', { exact: true })
  await input.fill(edited)
  await btn(canvas, '载入画布').click()
  await expect(canvas.getByTestId('canvas').getByTestId('atom')).toHaveCount(8)
  await choose(page, canvas)
  await page.route(
    '**/batches/*/drawing',
    (route) => route.fulfill({ status: 409, json: { detail: '模拟版本冲突' } }),
    { times: 1 },
  )
  await btn(picker(page), '按所选位置匹配全部化合物').click()
  await expect(page.getByRole('dialog', { name: '设置可变连接位点' })).toContainText('模拟版本冲突')
  await page.keyboard.press('Escape')
  await expect(canvas).not.toContainText('模拟版本冲突')
  await expect(input).toHaveValue(edited)
  await expect(canvas.getByTestId('canvas').getByTestId('atom')).toHaveCount(8)
  await expect(btn(canvas, '设置可变连接位点')).toBeEnabled()
  await btn(canvas, '取消').click()
  const discard = btn(page, '关闭画布')
  if (await discard.isVisible()) await discard.click()
  await expect(preview.locator('.drawing-totals')).toHaveText(text)
  expect(posts.filter((path) => path.endsWith('/drawing'))).toHaveLength(2)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('画布选位遇到重做保护可返回原选位，再确认只匹配一次', async ({ page }, info) => {
  const rows = ['Cl', 'Br', 'C', 'CC'].map((s, i) => `${i + 1},Fc1cc(CCO)ccc1${s}`)
  const { head, issues } = await beginProvided(page, info, ['ID,SMILES', ...rows].join('\n'))
  await recognizeFormula(page, 'Fc1cc([*:1][*:2])ccc1[*:3]')
  await btn(page, '预览匹配结果').click()
  await btn(page, '全部工具').click()
  const preview = dialog(page, '匹配结果预览')
  const panel = preview.getByRole('region', { name: '按完整片段选择' })
  await panel
    .locator('.fc-plan')
    .and(panel.getByRole('button', { name: /R1 2 个原子/ }))
    .click()
  await panel.locator('.fc-apply').click()
  await btn(panel, '撤销上次片段选择').click()
  await btn(preview, '回画布修改').click()
  const canvas = dialog(page, '绘制整批通式')
  await expect(btn(canvas, '设置可变连接位点')).toBeEnabled({ timeout: 35000 })
  await btn(canvas, '通过 SMILES 载入结构').click()
  await canvas.getByLabel('结构 SMILES', { exact: true }).fill('Fc1cc([*:1])ccc1[*:2]')
  await btn(canvas, '载入画布').click()
  await expect(canvas.getByTestId('canvas').getByTestId('atom')).toHaveCount(9)
  await choose(page, canvas)
  const requests = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/drawing'))
      requests.push(request.postDataJSON())
  })
  const guard = dialog(page, '重新匹配并放弃旧重做记录？')
  const submit = btn(picker(page), '按所选位置匹配全部化合物')
  await submit.click()
  await btn(guard, '返回设置').click()
  await expect(submit).toBeEnabled()
  await submit.click()
  await expect(guard).toBeVisible()
  expect(requests).toHaveLength(0)
  await btn(guard, '确认重新匹配').click()
  await expect(preview).toBeVisible()
  await expect(picker(page)).toHaveCount(0)
  expect(requests).toHaveLength(1)
  expect(requests[0].positions.ends[0].targets.length).toBeGreaterThan(1)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('画布取消选位保留编辑器实例和关闭去向，再选位可按指定位置匹配', async ({ page }, info) => {
  const { issues, head, posts } = await start(page, info)
  const intake = dialog(page, '载入已有通式')
  const canvas = dialog(page, '绘制整批通式')
  await btn(intake, '先修改通式').click()
  await expect(btn(canvas, '设置可变连接位点')).toBeEnabled({ timeout: 35000 })
  const previous = await canvas.getByTestId('canvas').elementHandle()
  const count = await canvas.getByTestId('atom').count()
  expect(count).toBeGreaterThan(0)
  await choose(page, canvas)
  await btn(picker(page), '取消选位').click()
  await expect(canvas).toBeVisible()
  expect(await previous.evaluate((node) => node.isConnected)).toBe(true)
  await expect(canvas.getByTestId('atom')).toHaveCount(count)
  await btn(canvas, '取消').click()
  await expect(intake).toBeVisible()
  expect(posts).toEqual([])
  await btn(intake, '先修改通式').click()
  await expect(btn(canvas, '设置可变连接位点')).toBeEnabled({ timeout: 35000 })
  await choose(page, canvas)
  const sent = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/drawing'))
  await btn(picker(page), '按所选位置匹配全部化合物').click()
  expect((await sent).postDataJSON().positions.ends[0].targets.length).toBeGreaterThan(1)
  await expect(dialog(page, '匹配结果预览')).toBeVisible()
  expect(posts.filter((path) => path.endsWith('/drawing'))).toHaveLength(1)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('预览取消选位保留原结果，已保存主图取消选位回通式设计', async ({ page }, info) => {
  const { head, posts, issues } = await start(page, info)
  await choose(page, dialog(page, '载入已有通式'))
  await picker(page).locator('.attachment-tab').nth(1).click()
  await picker(page)
    .getByRole('button', { name: /选中本环/ })
    .click()
  await btn(picker(page), '按所选位置匹配全部化合物').click()
  const preview = dialog(page, '匹配结果预览')
  const actual = preview.getByRole('region', { name: '实际连接位置' })
  await expect(actual).toContainText('已选 2 种连接图')
  const selection = actual.getByRole('combobox')
  const [value] = await selection.selectOption({ index: 1 })
  const before = [...posts]
  await btn(preview, '修改可变连接位点').click()
  await btn(picker(page), '固定原位').click()
  await btn(picker(page), '取消选位').click()
  await expect(selection).toHaveValue(value)
  await expect(actual).toContainText('已选 2 种连接图')
  expect(posts).toEqual(before)
  await btn(preview, '检查保存影响').click()
  await dialog(page, '批量提取取代基')
    .getByRole('button', { name: /创建基础稿|确认.*保存|建稿/ })
    .last()
    .click()
  await expect(page.getByRole('table', { name: '取代基结构矩阵' })).toBeVisible()
  const current = await head()
  expect(current).toBeTruthy()
  await page
    .getByRole('navigation', { name: '工作步骤' })
    .getByRole('button', { name: /通式设计/ })
    .click()
  const saved = btn(page, '查看主图和可变连接位点')
  await saved.click()
  await btn(picker(page), '固定原位').click()
  const after = [...posts]
  await btn(picker(page), '取消选位').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(saved).toBeVisible()
  expect(posts).toEqual(after)
  expect(await head()).toBe(current)
  expect(issues).toEqual([])
})

test('画布选位提交失败后固定原位重试不沿用授权，重新勾选才可请求一次建议', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  for (const [url, key] of [
    ['**/api/projects/*/workspace', 'chain_ai_auto'],
    ['**/drawing', 'ai_available'],
  ]) {
    await page.route(url, async (route) => {
      const response = await route.fetch()
      await route.fulfill({ response, json: { ...(await response.json()), [key]: true } })
    })
  }
  const calls = []
  await page.route('**/drawing/compare', async (route) => {
    calls.push(route.request().postDataJSON())
    await route.fulfill({ json: { note: '本地模拟建议', trials: [], rounds: 1 } })
  })
  const { issues, head } = await beginProvided(
    page,
    info,
    'ID,SMILES\nA,N#Cc1cc(Cl)cc(CO)c1\nB,N#Cc1cc(Cl)cc(CN)c1\n',
  )
  await recognizeFormula(page, 'N#Cc1cc(Cl)cc([*:17][*:26][*:32])c1')
  await btn(page, '预览匹配结果').click()
  await btn(page, '全部工具').click()
  await btn(page, '拆分设置').click()
  const permission = page.getByLabel(/本机无法判定时允许/)
  await page.getByLabel('拆分要求（选填）').fill('靠近母核只留一小段，第二段不占原子')
  await permission.check()
  await btn(page.getByRole('dialog', { name: '自定义通式并批量提取取代基' }), '绘制通式').click()
  const canvas = page.getByRole('dialog', { name: '绘制整批通式' })
  await expect(btn(canvas, '设置可变连接位点')).toBeEnabled({ timeout: 35000 })
  await btn(canvas, '设置可变连接位点').click()
  const picker = page.getByRole('region', { name: '设置可变连接位点' })
  await picker.locator('.attachment-point:not(.origin)').first().click({ timeout: 6000 })
  await page.route(
    '**/drawing',
    (route) => route.fulfill({ status: 409, json: { detail: '模拟版本冲突' } }),
    { times: 1 },
  )
  const first = page.waitForRequest('**/drawing')
  await btn(picker, '按所选位置匹配全部化合物').click()
  expect((await first).postDataJSON().positions.ends[0].targets.length).toBeGreaterThan(1)
  await expect(canvas).toContainText('模拟版本冲突')
  await btn(picker, '取消选位').click()
  const retried = page.waitForRequest('**/drawing')
  const report = page.waitForResponse('**/drawing/assist')
  await btn(canvas, '预览匹配结果').click()
  expect((await retried).postDataJSON().positions).toBeUndefined()
  expect((await (await report).json()).follow_up).toBeTruthy()
  await btn(page, '拆分设置').click()
  await expect(permission).not.toBeChecked()
  expect.soft(calls, '重试时不得使用上一次预览的授权').toHaveLength(0)
  const previous = calls.length
  await permission.check()
  const renewed = page.waitForResponse('**/drawing')
  await btn(page, '预览匹配结果').click()
  const job = await (await renewed).json()
  await expect.poll(() => calls.length).toBe(previous + 1)
  expect(calls.at(-1)).toMatchObject({
    job_id: job.job_id,
    use_model: true,
    interpret: true,
    include_structures: false,
  })
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

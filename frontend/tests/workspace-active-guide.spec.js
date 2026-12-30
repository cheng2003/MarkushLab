import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

const button = (scope, name) => scope.getByRole('button', { name, exact: true })
const sides = 'Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC'.split(' ')
const ids = sides.map((_, i) => String(i + 1).padStart(3, '0'))
const csv = ['ID,SMILES', ...sides.map((s, i) => ids[i] + ',Fc1cc(CCO)ccc1' + s)].join('\n')
test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', '仅在隔离合成项目运行')

async function preview(page, info) {
  const project = await beginProvided(page, info, csv)
  await recognizeFormula(page, 'Fc1cc([*:1][*:2])ccc1[*:3]')
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const dialog = page.getByRole('dialog', { name: '匹配结果预览' })
  const lesson = dialog.locator('.drawing-lesson')
  await expect(lesson).toBeVisible()
  return { ...project, dialog, lesson, single: dialog.getByRole('region', { name: '单独调整分子' }) }
}

test('主动示范只推荐未定编号，手选、暂缓和锁定不等于同意示范', async ({ page }, info) => {
  const calls = []
  page.on('request', (request) => {
    if (request.url().endsWith('/drawing/guide')) calls.push(request.postDataJSON())
  })
  const { head, issues, dialog, lesson, single } = await preview(page, info)
  const summary = dialog.locator('.drawing-totals')
  await expect(button(summary, '先核对 001')).toBeVisible()
  await expect(summary).toContainText('本机初估可帮助判断另外 11 条')
  expect(calls[0]).toMatchObject({ use_model: false, consent: false, example_ids: [], held_ids: [] })
  await page.screenshot({ path: info.outputPath('guide.png') })
  await button(summary, '先核对 001').click()
  await expect(single).toContainText('只调整 001')
  await expect(single.getByRole('img', { name: '分子 001', exact: true })).toBeVisible()
  await button(single, '本轮暂缓 001').click()
  await expect(button(summary, '先核对 002')).toBeVisible()
  await expect(summary).toContainText('本机初估可帮助判断另外 10 条')
  expect(calls.at(-1)).toMatchObject({ held_ids: ['001'], example_ids: [] })
  await button(summary, '先核对 002').click()
  await button(single, '采用拆分方式 1（1 条）').click()
  const example = dialog.getByLabel('将 002 作为示范')
  await expect(example).toBeVisible()
  await expect(example).not.toBeChecked()
  await expect(button(summary, '先核对 003')).toBeVisible()
  expect(calls.at(-1)).toMatchObject({ held_ids: ['001'], manual_ids: ['002'], example_ids: [] })
  const lock = dialog.getByLabel('锁定本次选择的 1 条分配结果')
  await lock.check()
  await expect(lesson).toHaveCount(0)
  await expect(button(summary, '先核对 003')).toHaveCount(0)
  await lock.uncheck()
  await example.check()
  await expect(lesson.locator('summary').first()).toContainText('已示范 1 条')
  if (!(await lesson.getByLabel('本次批量拆分要求').isVisible()))
    await lesson.locator('summary').first().click()
  await expect(button(lesson, 'AI 分析')).toHaveCount(0)
  await expect.poll(() => calls.at(-1).example_ids).toEqual(['002'])
  const learned = page.waitForResponse('**/drawing/learn')
  await button(lesson, '本机核对').click()
  const result = await learned
  const body = result.request().postDataJSON()
  expect(body).toMatchObject({ held_ids: ['001'], example_ids: ['002'], use_model: false, consent: false })
  expect(body).not.toHaveProperty('refine')
  const plan = await result.json()
  expect(plan.ids.sort()).toEqual(ids.slice(2))
  await expect(lesson).toContainText(plan.analysis.summary)
  await expect(button(lesson, '填入 10 条')).toBeVisible()
  await expect(summary).toContainText('本图已选 1 / 12 条')
  await button(lesson, '填入 10 条').click()
  await expect(dialog).toContainText('按规则已填 10 条')
  await button(dialog, '撤销批填，保留手选').click()
  await expect(summary).toContainText('本图已选 1 / 12 条')
  await expect(summary).toContainText('暂不采用 1 条')
  expect(calls.every((c) => !c.use_model && !c.consent && !('refine' in c))).toBe(true)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

// Simulate the server capability and AI responses entirely within the test routes.
async function offerAnalysis(page) {
  await page.route('**/drawing/assist', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), lesson_ai: true } })
  })
}

test('迟到的推荐不能覆盖新要求，AI 多轮分析仅限明确点击并展示核对依据', async ({ page }, info) => {
  await offerAnalysis(page)
  const sent = []
  await page.route('**/drawing/learn', (route) => {
    sent.push(route.request().postDataJSON())
    return route.fulfill({
      json: {
        ids: [],
        remaining: 12,
        used_model: true,
        examples: [],
        conditions: {},
        reasons: {},
        analysis: {
          summary: '两种切法都有可能，请核对连接端。',
          steps: [{ title: '本机复查', detail: '现有要求不能区分这两种切法。' }],
          groups: [{ reason: '需核对连接端', ids }],
        },
      },
    })
  })
  let finish
  const held = new Promise((resolve) => {
    finish = resolve
  })
  const queries = []
  await page.route('**/drawing/guide', async (route) => {
    const body = route.request().postDataJSON()
    queries.push(body)
    if (!body.instruction) {
      const response = await route.fetch()
      await held
      return route.fulfill({ response })
    }
    return route.fulfill({ json: { question: null, checked: 12, remaining: 12, partial: false } })
  })
  const { head, issues, dialog, lesson } = await preview(page, info)
  await lesson.locator('summary').first().click()
  await expect(lesson).toContainText('匿名片段特征')
  await expect(lesson).toContainText('汇总计数')
  await expect(lesson).toContainText('最多 3 轮')
  await expect.poll(() => queries.length).toBe(1)
  const field = lesson.getByLabel('本次批量拆分要求')
  await field.fill('R1 保留靠近母核的一段')
  await expect.poll(() => queries.at(-1).instruction).toBe(await field.inputValue())
  finish()
  await expect(field).toBeFocused()
  await expect(button(dialog, '先核对 001')).toHaveCount(0)
  expect(sent).toEqual([])
  await button(lesson, 'AI 分析').click()
  await expect(lesson).toContainText('两种切法都有可能，请核对连接端。')
  expect(sent).toHaveLength(1)
  expect(sent[0]).toMatchObject({ refine: true, consent: true, use_model: true, example_ids: [] })
  await lesson.getByText('查看分析过程', { exact: true }).click()
  await expect(lesson.getByText('现有要求不能区分这两种切法。', { exact: false })).toBeVisible()
  await lesson.getByText('需核对连接端 · 12 条', { exact: true }).click()
  await expect(lesson.getByText(ids.join('、'), { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('analysis.png') })
  await expect(lesson.getByRole('button', { name: /^填入/ })).toHaveCount(0)
  await field.fill('新要求')
  await expect(lesson).not.toContainText('两种切法都有可能')
  await expect(button(dialog, '先核对 001')).toHaveCount(0)
  expect(sent).toHaveLength(1)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('已保存并锁定的 012 不进入推荐或影响名单，仍可返回原流程', async ({ page }, info) => {
  const { head, issues, dialog, lesson, single } = await preview(page, info)
  const panel = dialog.getByRole('region', { name: '按完整片段选择' })
  await panel.locator('.fc-source summary').click()
  await button(panel, '单独调整 012').click()
  await button(single, '采用拆分方式 1（1 条）').click()
  await dialog.getByLabel('锁定本次选择的 1 条分配结果').check()
  await button(dialog, '保存部分稿…').click()
  await button(page, '建待核对稿（1 条）').click()
  await expect(page.locator('.ws-table')).toBeVisible()
  const prior = await head()
  await page
    .getByRole('navigation', { name: '工作步骤' })
    .getByRole('button', { name: /通式设计/ })
    .click()
  await button(page, '编辑当前通式').click()
  const next = page.waitForResponse('**/drawing/guide')
  await button(page.getByRole('dialog', { name: '编辑当前通式' }), '预览匹配结果').click()
  await button(page, '全部工具').click()
  const response = await next
  expect(response.request().postDataJSON().example_ids).toEqual([])
  const { question } = await response.json()
  expect(question).toMatchObject({ id: '001', low: 10, high: 10 })
  expect(question.affected).not.toContain('012')
  expect(question.choices.flatMap((c) => c.ids)).not.toContain('012')
  await button(dialog, '先核对 001').click()
  await button(single, '返回示范核对').click()
  await lesson.getByText('为什么建议先看 001').click()
  await expect(lesson.getByText(/拆分方式 1 · 预计影响 10 条/)).toBeVisible()
  await button(lesson, '返回片段确认').click()
  await expect(single).toHaveCount(0)
  await expect(panel).toBeVisible()
  await expect(dialog.getByLabel('将 012 作为示范')).toHaveCount(0)
  expect(await head()).toBe(prior)
  expect(issues).toEqual([])
})

test('AI 分析期间可手选，变更中止旧请求，警告保留解释', async ({ page }, info) => {
  await offerAnalysis(page)
  let release
  const held = new Promise((resolve) => {
    release = resolve
  })
  let calls = 0
  await page.route('**/drawing/learn', async (route) => {
    if (++calls === 1) {
      await held
      return route.fulfill({ json: { warning: '已过期的答复' } })
    }
    return route.fulfill({
      json: {
        warning: '示范和文字要求冲突。',
        analysis: { summary: '请核对示范。', steps: [{ title: '本机复查', detail: '未通过示范复查。' }] },
      },
    })
  })
  const { head, issues, dialog, lesson, single } = await preview(page, info)
  await button(dialog, '先核对 001').click()
  await lesson.locator('summary').first().click()
  const field = lesson.getByLabel('本次批量拆分要求')
  await field.fill('R1 保留靠近母核的一段')
  const incoming = page.waitForRequest('**/drawing/learn')
  await button(lesson, 'AI 分析').click()
  const id = (await incoming).headers()['x-markush-preview']
  await expect(field).toBeEnabled()
  await expect(button(lesson, '停止分析')).toBeEnabled()
  const cancel = page.waitForRequest('**/ai/previews/' + id + '/cancel')
  await button(single, '采用拆分方式 1（1 条）').click()
  await cancel
  release()
  await expect(dialog.getByLabel('将 001 作为示范')).not.toBeChecked()
  await expect(button(lesson, '停止分析')).toHaveCount(0)
  await button(lesson, 'AI 分析').click()
  await expect(lesson).toContainText('示范和文字要求冲突。')
  await lesson.getByText('查看分析过程', { exact: true }).click()
  await expect(lesson).toContainText('未通过示范复查。')
  await expect(lesson).not.toContainText('已过期的答复')
  await expect(lesson.getByRole('button', { name: /^填入/ })).toHaveCount(0)
  expect(calls).toBe(2)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

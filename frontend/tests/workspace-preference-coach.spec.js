import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', '仅在隔离合成项目运行')

const button = (scope, name) => scope.getByRole('button', { name, exact: true })
const sides = 'Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC'.split(' ')
const lines = sides.map((side, i) => String(i + 1).padStart(3, '0') + ',Fc1cc(CCO)ccc1' + side)
const csv = ['ID,SMILES', ...lines].join('\n')

test('两次单独调整后本机归纳，保留暂缓和手选，记忆仅本项目复验', async ({ page }, info) => {
  const calls = []
  page.on('request', (request) => {
    if (request.url().endsWith('/drawing/learn')) calls.push(request.postDataJSON())
  })
  const { head, issues } = await beginProvided(page, info, csv)
  await recognizeFormula(page, 'Fc1cc([*:1][*:2])ccc1[*:3]')
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const dialog = page.getByRole('dialog', { name: '匹配结果预览' })
  const summary = dialog.locator('.drawing-totals')
  const single = dialog.getByRole('region', { name: '单独调整分子' })
  const coach = dialog.getByRole('region', { name: '拆分偏好建议' })
  const stored = () =>
    page.evaluate(() =>
      Object.keys(localStorage)
        .filter((k) => k.startsWith('["markush.projectPreference.v1",'))
        .map((k) => JSON.parse(localStorage.getItem(k))),
    )
  await button(summary, '先核对 001').click()
  await button(single, '本轮暂缓 001').click()
  for (const id of ['002', '003']) {
    await button(summary, '先核对 ' + id).click()
    await button(single, '采用拆分方式 1（1 条）').click()
    await expect(dialog.getByLabel('将 ' + id + ' 作为示范')).not.toBeChecked()
  }
  await expect(button(coach, '确认填入 9 条未选')).toBeVisible()
  await expect(summary).toContainText('本图已选 2 / 12 条')
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatchObject({
    held_ids: ['001'],
    example_ids: ['002', '003'],
    instruction: '',
    coach: true,
    use_model: false,
    consent: false,
  })
  expect(await stored()).toEqual([])
  await button(coach, '仅本项目记住这条规则').click()
  await expect(coach).toContainText('已在本机记住这条项目规则')
  const [rule] = await stored()
  expect(Object.keys(rule).sort()).toEqual(['basis', 'groups', 'sites'])
  expect(rule.groups.flat().every((term) => /^[0-9a-f]{64}$/.test(term))).toBeTruthy()
  await button(coach, '确认填入 9 条未选').click()
  await expect(dialog).toContainText('按规则已填 9 条')
  await button(dialog, '撤销批填，保留手选').click()
  await expect(summary).toContainText('本图已选 2 / 12 条')
  await expect(summary).toContainText('暂不采用 1 条')
  await button(single, '本轮暂缓 003').click()
  await expect(coach).toContainText('已在本机复核本项目的拆分偏好')
  expect(calls.at(-1)).toMatchObject({
    example_ids: ['002'],
    project_rule: rule,
    consent: false,
    use_model: false,
  })
  expect(calls.at(-1).held_ids.sort()).toEqual(['001', '003'])
  await button(coach, '忘记本项目规则').click()
  await expect(button(coach, '确认填入 9 条未选')).toHaveCount(0)
  expect(await stored()).toEqual([])
  expect(calls.every((body) => !body.use_model && !body.consent && !body.refine)).toBe(true)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

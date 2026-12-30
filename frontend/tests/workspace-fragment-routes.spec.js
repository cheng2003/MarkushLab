import { test, expect } from '@playwright/test'
import { downloadWord } from './fixtures/project.js'
import { writeFile } from 'node:fs/promises'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Isolated workspace only')
const button = (node, name) => node.getByRole('button', { name, exact: typeof name === 'string' })
const click = (node, name) => button(node, name).click()

// Cross independent attachment sites with fifteen terminal fragments.
const formula =
  '[*:1]c1cc([*:4][*:5][*:8][*:9])c2nc([*:10])c3c(c2c1[*:11])[*:3]C(=O)NCC[*:6]c1nc([*:12])c(N4CCN([*:13])CC4)cc1[*:7]CCO3'
const patterns = [
  'Fc1cc({})c2nc(C)c3c(c2c1F)CC(=O)NCCOc1nc(C)c(N4CCN(C)CC4)cc1OCCO3',
  'Clc1cc({})c2nc(OC)c3c(c2c1C)CCC(=O)NCCOc1nc(Cl)c(N4CCN(CCO)CC4)cc1OCCO3',
  'Cc1cc({})c2nc(F)c3c(c2c1Cl)CC(=O)NCCNc1nc(OC)c(N4CCN(C6CC6)CC4)cc1OCCO3',
  'OCc1cc({})c2nc(N)c3c(c2c1OC)CCC(=O)NCCNc1nc(F)c(N4CCN(C(=O)C)CC4)cc1OCCO3',
  'N#Cc1cc({})c2nc(C)c3c(c2c1F)CC(=O)NCCOc1nc(C)c(N4CCN(CCOC)CC4)cc1CCCO3',
  'Oc1cc({})c2nc(OC)c3c(c2c1C)CCC(=O)NCCOc1nc(Cl)c(N4CCN(CC)CC4)cc1CCCO3',
  'CCc1cc({})c2nc(F)c3c(c2c1Cl)CC(=O)NCCNc1nc(OC)c(N4CCN(C(C)C)CC4)cc1CCCO3',
]
const series =
  'CCOCC CCNCC COCCO CNCCO CCCOC OCCNC OCCOC CCCCO CCCCN CCN(C)CC OCCCO CCNC(=O)C CCOC6CC6 CCNc6ccncc6 COCCN6CCOCC6'.split(
    ' ',
  )
const molecules = patterns.flatMap((pattern) => series.map((side) => pattern.replace('{}', side)))
const csv = [
  'ID,SMILES',
  ...molecules.map((smiles, i) => 'M' + String(i + 1).padStart(3, '0') + ',' + smiles),
].join('\n')
test('105 条跨页核对完整片段、锁定例外和单号重选', async ({ page: p }, i) => {
  test.setTimeout(180000)
  const { root, head, issues } = await beginProvided(p, i, csv)
  await recognizeFormula(p, formula)
  const panel = p.getByRole('region', { name: '按完整片段选择' })
  const table = p.locator('.ws-table')
  const edit = async (openTools = true) => {
    await expect(button(p, '编辑当前通式')).toBeEnabled()
    await click(p, '编辑当前通式')
    const request = p.waitForResponse('**/drawing/fragment-choices')
    await click(p.getByRole('dialog', { name: '编辑当前通式' }), '预览匹配结果')
    if (openTools) await click(p, '全部工具')
    expect((await request).ok()).toBeTruthy()
    await expect(button(panel, '查编号或选变量')).toBeVisible()
    await expect(panel.getByLabel('查找完整分子编号')).toHaveCount(0)
    await click(panel, '查编号或选变量')
    await expect(panel.getByLabel('查找完整分子编号')).toBeVisible()
  }
  const save = async () => {
    await click(p, '核验并查看保存影响')
    await click(p, '保存新版本')
    await expect(table).toBeVisible()
  }
  const reopen = async () => {
    await p.reload()
    await expect(table).toBeVisible()
    const revision = await head()
    const result = await (
      await p.request.get(root + '/revisions/' + revision + '/workspace/variables')
    ).json()
    const rows = new Map(result.rows.map((r) => [r.id, r]))
    expect(rows.size).toBe(105)
    expect(rows.get('M001').locked).toBe(true)
    expect(rows.get('M001').cells['0/R4'][0].atoms).toEqual([4, 5])
    return { rows, revision, result }
  }
  const first = p.waitForResponse('**/drawing/fragment-choices')
  await click(p, '预览匹配结果')
  await click(p, '全部工具')
  expect((await first).ok()).toBeTruthy()
  await expect(panel.locator('.fc-filters select, .fc-filters input')).toHaveCount(0)
  await expect(panel.locator('.fc-detail summary')).toHaveCount(1)
  await expect(panel.locator('.fc-detail')).not.toContainText(/切口 [a-f0-9]{8}/)
  await expect(p.locator('.network-check')).toBeHidden()
  await click(panel, '更多拆分工具')
  await click(panel, '检查通式连接')
  await expect(p.locator('.network-check')).toBeVisible()
  await p.locator('.network-check > summary').click()
  await expect(p.locator('.network-check')).toBeHidden()
  const families = p.getByRole('region', { name: '逐类核对' })
  await expect(families).toHaveCount(0)
  await click(panel, '更多拆分工具')
  await click(panel, '逐类比较整套取值')
  await expect(families).toBeVisible()
  await click(p, '返回片段确认')
  await expect(families).toHaveCount(0)
  await panel.locator('.fc-source summary').click()
  await click(panel, '单独调整 M001')
  await click(p, '采用拆分方式 1（1 条）')
  await p.getByRole('checkbox', { name: '锁定本次选择的 1 条分配结果' }).check()
  await click(p, '保存部分稿…')
  await click(p, '建待核对稿（15 条）')
  await click(p, '异常与待核对 90')
  await click(p, '批量处理待确认项')
  const dialog = p.getByRole('dialog', { name: /选择拆分方式 · M002/ })
  await expect(dialog).toContainText('共 1 条可按同一方式处理')
  expect.soft(await dialog.innerText()).toContain('完整片段')
  const toDesign = '返回通式设计按完整片段批选'
  await expect(button(dialog, toDesign)).toBeEnabled()
  await click(dialog, toDesign)
  await edit()
  await click(panel, /^应用此切口（6 条）/)
  for (let j = 0; j < 12; j++) {
    const action = button(panel, /^应用此切口（7 条）/)
    await expect(action).toBeEnabled()
    await action.press('Enter')
  }
  await save()
  const before = await reopen()
  await click(p, /^核对 M001 R4 /)
  await click(p, '查看完整片段与切口')
  const pop = p.locator('.fc-saved')
  const plans = pop.locator('.fc-plan')
  await expect(plans).toHaveCount(2)
  const matrix = before.result.fragment_sets.find((f) =>
    f.plans.some((plan) => plan.sources.some((row) => row.id === 'M001')),
  )
  expect(matrix.plans.map((plan) => plan.sources.length)).toEqual([6, 1])
  for (const [index, plan] of matrix.plans.entries()) {
    expect.soft(await plans.nth(index).getAttribute('data-cut')).toBe(plan.id)
    expect
      .soft(await plans.nth(index).innerText())
      .toContain('切法 ' + (index + 1) + ' · ' + plan.sources.length + ' 条 · ' + plan.sources[0].id)
  }
  const sel = pop.locator('.fc-title select')
  await sel.selectOption('M016')
  expect.soft(await pop.innerText()).not.toContain('未找到 M001')
  await sel.selectOption('M001')
  await click(pop, /^切法 \d+ · 6 条/)
  expect.soft(await pop.innerText()).not.toContain('未找到 M001')
  await click(pop, '定位 M016 · R4')
  await writeFile(i.outputPath('matrix.json'), JSON.stringify(matrix))
  await click(p, '导出具体取代基')
  const exp = p.getByRole('dialog', { name: '导出具体取代基' })
  await click(exp, '仅选 R4')
  await exp.locator('.ws-fragment-evidence summary').click()
  const docPlans = exp.locator('[data-fragment="' + matrix.id + '"] .fe-plan')
  await expect(docPlans).toHaveCount(2)
  for (const [index, plan] of matrix.plans.entries()) {
    await expect(docPlans.nth(index)).toHaveAttribute('data-cut', plan.id)
    await expect(docPlans.nth(index)).toHaveAttribute(
      'data-sources',
      JSON.stringify(plan.sources.map((row) => row.id)),
    )
  }
  const file = await downloadWord(p, button(exp, /下载具体取代基 Word/))
  await file.saveAs(i.outputPath('R4.docx'))
  await click(exp, '返回核对')
  const inspect = p.locator('.ws-inspector')
  const route = '返回通式设计重选切口'
  for (const slot of ['R4', 'R9']) {
    await click(p, new RegExp('^核对 M016 ' + slot + ' '))
    expect.soft(await inspect.innerText()).toContain('独立连接')
    await expect(button(inspect, '调整切分位置')).toHaveCount(0)
  }
  await expect(button(inspect, route)).toBeEnabled()
  await click(inspect, route)
  await edit(false)
  await panel.getByLabel('查找完整分子编号').fill('M016')
  await click(panel, '查找')
  await panel.locator('.fc-source summary').click()
  await click(panel, '单独调整 M016')
  await click(p, '采用拆分方式 2（1 条）')
  await save()
  const after = await reopen()
  expect(after.revision).not.toBe(before.revision)
  const changed = []
  for (const [id, prior] of before.rows) {
    const current = after.rows.get(id)
    expect(current.rebuilt).toBe(true)
    for (const [key, values] of Object.entries(prior.cells)) {
      const atoms = (rows) => rows.map((c) => c.atoms)
      if (JSON.stringify(atoms(values)) !== JSON.stringify(atoms(current.cells[key]))) changed.push([id, key])
    }
  }
  expect(changed.sort()).toEqual([
    ['M016', '0/R5'],
    ['M016', '0/R8'],
  ])
  expect(issues).toEqual([])
})

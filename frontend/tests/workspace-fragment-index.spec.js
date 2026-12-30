import { expect, test } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

const button = (root, name) => root.getByRole('button', { name, exact: true })

test('首次匹配按来源追溯完整片段，不改变已有的整批选择', async ({page}, info) => {
  const tails = ['CCO', 'CCN', 'CCCl', 'CCBr', 'CCF', 'CCS', 'OCC', 'OCS', 'NCN', 'NCC', 'NCO', 'COC', 'CNC', 'CSC', 'OCO']
  const sides = ['Cl', 'Br', 'C', 'CC', 'CCC', 'CCCC', 'CCCCC', 'C(C)C', 'C(C)(C)C', 'C#N', 'O', 'OC',
    'OCC', 'OCCC', 'N', 'NC', 'NCC', 'N(C)C', 'S', 'SC', 'C1CC1', 'C1CCC1', 'C1CCCC1', 'C1CCCCC1',
    'C(=O)C', 'C(=O)N', 'C(=O)O']
  const values = sides.flatMap(s => tails.map(t => 'Fc1cc(' + t + ')ccc1' + s)).slice(0, 400)
  const csv = ['ID,SMILES', ...values.map((s, i) => String(i+1).padStart(3, '0') + ',' + s)].join('\n')
  test.setTimeout(180000)
  const {issues, root} = await beginProvided(page, info, csv)
  await recognizeFormula(page, 'Fc1cc([*:1][*:2])ccc1[*:3]')
  const receipt = page.waitForResponse(r => r.url().endsWith('/drawing') && r.request().method() === 'POST')
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  const {job_id} = await (await receipt).json()
  const panel = page.getByRole('region', {name: '批量设置切分位置'})
  await expect(panel).toBeVisible({timeout: 100000})
  const path = root + '/jobs/' + job_id + '/drawing-fragments'
  const response = await page.request.get(path + '?site=R1')
  expect(response.ok()).toBeTruthy()
  const {summary, groups} = await response.json()
  expect(summary.inputs).toBe(400)
  expect(summary.molecules).toBe(400)
  expect(groups).toHaveLength(1)
  expect(groups[0].sites).toEqual(['R1','R2'])
  expect(groups[0].fragments).toHaveLength(15)
  const sources = groups[0].fragments.flatMap(f => f.sources.map(s => s.id))
  expect(sources).toHaveLength(400)
  expect(new Set(sources).size).toBe(400)
  const sample = groups[0].fragments.find(f => f.sources.some(s => s.id === '001'))
  const byFragment = await (await page.request.get(path + '?fragment=' + sample.id)).json()
  const ids = byFragment.groups[0].fragments[0].sources.map(s => s.id)
  expect(ids).toContain('016')
  expect(ids).not.toContain('002')
  await expect(panel).toContainText('400 条')
  await page.screenshot({path: info.outputPath('initial-preview.png')})
  await panel.getByRole('button',{name: /切在第 1 个基团段后/}).click()
  const back = button(page, '返回修改')
  await expect(back).toBeVisible({timeout: 60000})
  await back.click()
  await expect(page.locator('.drawing-totals')).toContainText('本图已选 400 / 400')
  await button(panel, '取消批量选择').click()
  await expect(page.locator('.drawing-totals')).toContainText('待选拆分方式 400 条')
  expect(issues).toEqual([])
})

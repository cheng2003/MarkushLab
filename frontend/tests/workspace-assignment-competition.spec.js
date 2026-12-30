import { test, expect } from '@playwright/test'
import { openProject, waitJob } from './fixtures/project.js'
import { recognizeFormula } from './fixtures/workspace-import.js'

const button = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' })
async function seed(page, title, rows, groups) {
  const root = '/api/projects/' + (await openProject(page, title))
  const headers = { 'X-Markush-Request': '1' }
  const file = {
    name: 'source.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(['ID,SMILES', ...rows].join('\n')),
  }
  const uploaded = await page.request.post(root + '/imports', { headers, multipart: { file } })
  expect(uploaded.ok()).toBeTruthy()
  const batch = await uploaded.json()
  await waitJob(page, root, batch.job_id)
  const saved = await page.request.post(root + '/revisions', {
    headers,
    data: { title, stage: 1, batch_id: batch.batch_id, groups },
  })
  expect(saved.ok()).toBeTruthy()
  const { revision_id, job_id } = await saved.json()
  await waitJob(page, root, job_id)
  await page.reload()
  return {
    root,
    revision_id,
    head: async () => (await (await page.request.get(root)).json()).project.head_id,
  }
}

test('同式分组重画按编号显示原子和锚点，选定后再核对影响', async ({ page }, info) => {
  const core = 'NC([*:1])([*:2])C([*:3])C([*:4])([*:5])F'
  const { revision_id, head } = await seed(
    page,
    info.title,
    ['A,NC1(Cl)CC(F)(Br)[C@H]1C', 'B,NC1(Cl)CC(F)(Br)[C@@H]1C'],
    [
      { name: 'A', core, assignments: { A: ['Br[*:5]', 'C([*:2])[*:4]', 'C[*:3]', 'Cl[*:1]'] } },
      { name: 'B', core, assignments: { B: ['Br[*:4]', 'C[C@H]([*:1])[*:5]', 'Cl[*:2]', '[H][*:3]'] } },
    ],
  )
  await button(page.getByRole('navigation', { name: '工作步骤' }), /通式设计/).click()
  await button(page, '导入或粘贴通式').click()
  await recognizeFormula(page, core)
  await button(page, '预览匹配结果').click()
  await button(page, '全部工具').click()
  await expect(page.getByText('编号 A · 沿用原稿切口', { exact: true })).toBeVisible()
  const different = page.locator('.drawing-option').filter({ hasText: '氢 · 无重原子 · 锚点 3' }).first()
  await different.locator('summary').filter({ hasText: '编号 A 与原稿的归属差异' }).click()
  await expect(different).toContainText('原子 8 · 锚点 7')
  await different.screenshot({ path: info.outputPath('cut.png') })
  await button(different, /^采用拆分方式/).click()
  await button(page, /^(检查保存影响|核验并查看保存影响)$/).click()
  const preview = page.getByRole('dialog', { name: '批量提取取代基' })
  await expect(preview).toContainText('编号 A 与原稿的归属差异')
  await expect(preview).not.toContainText('编号 B 与原稿的归属差异')
  expect(await head()).toBe(revision_id)
  await button(preview, /^(确认)?保存新版本$/).click()
  await expect(page.locator('.ws-table')).toBeVisible()
  await expect.poll(head).not.toBe(revision_id)
})

test('整理时逐号说明竞争通式的未核来源', async ({ page }, info) => {
  const chain = 'N' + 'C(F)(Cl)'.repeat(4)
  const { head, revision_id } = await seed(
    page,
    info.title,
    ['a,' + chain + 'C12C(O)(C1)C2', 'b,' + chain + 'C(F)(Cl)C(F)(Cl)O', 'c,NC'],
    [
      { name: 'hit', core: 'N[*:20]', assignments: { c: ['C[*:20]'] } },
      {
        name: 'pending',
        core: 'NC([*:1])([*:2])C([*:3])([*:4])C([*:5])([*:6])C([*:7])([*:8])C([*:9])([*:10])C([*:11])([*:12])O',
        assignments: {
          b: Array.from({ length: 12 }, (_, i) => (i % 2 ? 'F' : 'Cl') + '[*:' + (i + 1) + ']'),
        },
      },
      { name: 'old', core: 'O[*:21]', assignments: { a: [chain + 'C12CC1([*:21])C2'] } },
    ],
  )
  await button(page.getByRole('navigation', { name: '工作步骤' }), /取代基核对/).click()
  await button(page, '整理通式').click()
  const modal = page.getByRole('dialog', { name: '整理通式' })
  await button(modal, /^选择通式 old/).click()
  await button(modal, '移出当前方案').click()
  await expect(modal).toContainText('编号 a 未自动转移 · 通式「pending」')
  await expect(modal).toContainText('回到待分配 1 条 · a')
  expect(await head()).toBe(revision_id)
  await modal.screenshot({ path: info.outputPath('organize.png') })
  await button(modal, '确认整理并保存新版本').click()
  await expect.poll(head).not.toBe(revision_id)
})

import { test, expect } from '@playwright/test'
import { openProject } from './fixtures/project.js'
import { openSavedDraft } from './fixtures/saved-draft.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', '仅隔离本机')
test('基础稿的图文差异定位到变量与编号，查看后不写回稿件', async ({ page }, info) => {
  const headers = { 'X-Markush-Request': '1' }
  const project = await openProject(page, info.title)
  const root = '/api/projects/' + project
  const file = {
    name: 'check.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('id,SMILES\nN1,Fc1nccc(C)c1\nN2,Fc1nccc(CC)c1\nN3,Clc1nccc(C)c1\n'),
  }
  const upload = await page.request.post(root + '/imports', { headers, multipart: { file } })
  expect(upload.ok()).toBeTruthy()
  const { batch_id } = await upload.json()
  const result = await page.request.post(root + '/revisions', {
    headers,
    data: {
      batch_id,
      stage: 1,
      title: '检查',
      groups: [
        {
          name: '测试图',
          core: '[*:1]c1nccc([*:2])c1',
          assignments: {
            N1: ['F[*:1]', 'C[*:2]'],
            N2: ['F[*:1]', 'CC[*:2]'],
            N3: ['Cl[*:1]', 'C[*:2]'],
          },
        },
      ],
    },
  })
  expect(result.ok()).toBeTruthy()
  const snapshot = async () => (await (await page.request.get(root)).json()).project.head_id
  const head = await snapshot()
  expect(head).toBeTruthy()
  let evidence
  await page.route('**' + root + '/revisions/' + head, async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    const draft = data.stage1_draft
    evidence = draft.local_review
    draft.local_review = {
      ...evidence,
      count: 1,
      findings: [
        {
          claim: 1,
          formula: '式（I-1）',
          site: 'R2',
          message: '取值所连位置与标注不同。',
          ids: ['N2'],
          total: 1,
        },
      ],
    }
    await route.fulfill({ response, json: data })
  })
  await page.reload()
  await openSavedDraft(page)
  expect(evidence?.checked).toBe(4)
  expect(evidence?.count).toBe(0)
  const inspection = page.locator('details[aria-label="系统原稿图文核对"]')
  await inspection.locator('summary').click()
  await expect(inspection.getByRole('button')).toHaveCount(0)
  await expect(inspection).toContainText('取值所连位置与标注不同')
  await expect(inspection).toContainText('R2')
  await expect(inspection).toContainText('N2')
  expect(await snapshot()).toBe(head)
  const server = await (await page.request.get(root + '/revisions/' + head)).json()
  expect(server.stage1_draft.local_review.count).toBe(0)
  expect(await page.pageErrors()).toEqual([])
})

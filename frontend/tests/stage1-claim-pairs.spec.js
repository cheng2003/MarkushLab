import {openProject,downloadWord,openSystemPaper} from './fixtures/project.js'
import { expect, test } from '@playwright/test'

const headers = {'X-Markush-Request':'1'}
const assignments = {
  A:['Cl[*:1]','C[*:2]'], B:['Cl[*:1]','CC[*:2]'],
  C:['I[*:1]','C[*:2]'], D:['I[*:1]','CC[*:2]'],
}
const csv = [
  'id,SMILES',
  'A,ClCCOC(=O)NC', 'B,ClCCOC(=O)NCC',
  'C,ICCOC(=O)NC', 'D,ICCOC(=O)NCC',
].join('\n')

async function reopen(page) {
  await page.reload()
  await openSystemPaper(page)
}

async function openDraft(page, name, children, {write_combination_limits}={}) {
  const project = await openProject(page,test.info().repeatEachIndex ? name+' · 复验 '+test.info().repeatEachIndex : name)
  const root = '/api/projects/'+project
  const upload = await page.request.post(root+'/imports', {headers,multipart:{file:{
    name:'pairs.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const claims = [{id:'C1'}, ...children.map((ids,index)=>({
    id:'C'+(index+2),parent:'C1',combinations:{S:ids.map(id=>assignments[id])},
  }))]
  const saved = await page.request.post(root+'/revisions', {headers,data:{
    batch_id,stage:1,title:name,claims,write_combination_limits,
    groups:[{name:'S',core:'[*:1]CCOC(=O)N[*:2]',assignments}],
  }})
  expect(saved.status()).toBe(202)
  const {revision_id} = await saved.json()
  await reopen(page)
  const draft = page.getByRole('region', {name:'基础权利要求草稿'})
  await expect(draft.locator('.draft-paper .draft-formula:visible')).toHaveCount(claims.length)
  return {draft,lines:draft.locator('.draft-paper .draft-line:visible'),path:root+'/revisions/'+revision_id}
}

// Compare the entire sequence so a limitation attached to the wrong claim cannot pass.
const r1 = '在一些实施方案中，R1选自氯或碘。'
const r2 = /^在一些实施方案中，R2选自(?:甲基或乙基|乙基或甲基)。$/
const independent = ['1. 一种式（I-1）所示的化合物。', r1, r2]
const dependent = number => `${number}. 根据权利要求1所述的化合物，其结构如式（I-1）所示。`
const pairing = '本式各变量的取值须符合下列任一组限定。每组内各项同时满足。'
const crossed = ['1）R1为氯，R2为乙基。', '2）R1为碘，R2为甲基。']

test('默认逐位的独立项下，两个同级从属项各自写明互斥的两组搭配', async ({page})=>{
  const {draft,lines} = await openDraft(page,'合成案例 · 同级从属项', [['A','D'],['B','C']])
  await expect(lines).toHaveText([
    ...independent,
    dependent(2), r1, r2, pairing, '1）R1为氯，R2为甲基。', '2）R1为碘，R2为乙基。',
    dependent(3), r1, r2, pairing, ...crossed,
  ])
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByRole('group',{name:'逐项覆盖范围'}).locator('p')).toHaveText([
    '权利要求 1 · 命中 4 / 4 个结构',
    '权利要求 2 · 命中 2 / 2 个结构 · 已限定组合',
    '权利要求 3 · 命中 2 / 2 个结构 · 已限定组合',
  ])
})

test('未开启全局组合限定时，单个交叉配对从属项也须写明搭配', async ({page})=>{
  const {lines} = await openDraft(page,'合成案例 · 交叉配对', [['B','C']])
  await expect(lines).toHaveText([...independent, dependent(2), r1, r2, pairing, ...crossed])
})

test('从属项固定 R2 后其余取值可自由组合，正文仍逐位列出', async ({page})=>{
  const {lines} = await openDraft(page,'合成案例 · 固定第二位', [['B','D']])
  await expect(lines).toHaveText([...independent, dependent(2), r1, '在一些实施方案中，R2选自乙基。'])
})

test('取消可选限定时预览提示仍保留从属项的配对，保存后仅独立项恢复逐位', async ({page})=>{
  const {draft,lines,path} = await openDraft(page,'合成案例 · 取消可选限定', [['B','C']],{write_combination_limits:true})
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await draft.getByRole('button',{name:'取消取代基组合限制',exact:true}).click()
  const dialog = page.getByRole('dialog',{name:'取消取代基组合限制'})
  await expect(dialog).toContainText('从属项中明确指定的配对和化学适用条件仍会保留')
  for (const pair of crossed) await expect(dialog).toContainText(pair)
  const oldDraft = draft.filter({has:page.locator('a[href^="'+path+'/word?"]')})
  await expect(oldDraft).toBeVisible()
  const [saved] = await Promise.all([
    page.waitForResponse(r=>r.url().endsWith(path+'/changes/apply') && r.request().method()==='POST'),
    dialog.getByRole('button',{name:'取消限定并生成新版本'}).click(),
  ])
  expect(saved.ok()).toBe(true)
  const {revision_id} = await saved.json()
  expect(revision_id).toBeTruthy()
  expect(path.endsWith('/'+revision_id)).toBe(false)
  await expect(dialog).toBeHidden()
  // A refreshed draft can occupy the same region. Only the previous version must disappear.
  await expect(oldDraft).toBeHidden()
  await openSystemPaper(page)
  await expect(draft.locator('a[href*="/revisions/'+revision_id+'/word?"]')).toBeVisible()
  await expect(lines).toHaveText([...independent, dependent(2), r1, r2, pairing, ...crossed])
  await reopen(page)
  await expect(draft.locator('a[href*="/revisions/'+revision_id+'/word?"]')).toBeVisible()
  await expect(lines).toHaveText([...independent, dependent(2), r1, r2, pairing, ...crossed])
})

test('仅审核依据与当前核验结果一致的已保存版本显示已确认稿', async ({page},info)=>{
  const {draft,path} = await openDraft(page,'合成案例 · 审核依据', [])
  const pending = draft.getByRole('link',{name:'导出待核对稿 Word'})
  await expect(pending).toBeVisible()
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByRole('group',{name:'逐项覆盖范围'})).toContainText('权利要求 1 · 命中 4 / 4')
  const {stage1_assessment} = await (await page.request.get(path)).json()
  const review = await page.request.post(path+'/review',{headers,data:{
    expected_result_digest:stage1_assessment.current.result_digest,
  }})
  expect(review.ok()).toBe(true)
  await reopen(page)
  const confirmed=draft.getByRole('link',{name:'导出已确认稿 Word'})
  await expect(confirmed).toBeVisible()
  const [response,doc]=await Promise.all([
    page.waitForResponse(r=>r.url().includes(path+'/word?')),downloadWord(page,confirmed),
  ])
  const query=new URL(response.url()).searchParams
  for(const flag of ['system_only','chemdraw','image_fallback'])expect(query.get(flag)).toBe('true')
  const format=response.headers()['x-markush-word-format']
  expect(['images','chemdraw']).toContain(format)
  await expect(draft.getByRole('status')).toHaveText(
    (format==='images'?'已导出图片版 Word':'已导出含 ChemDraw 对象的 Word')+' · 已确认稿')
  await doc.saveAs(info.outputPath('confirmed.docx'))

  // Simulate historical snapshots and a derived preview only in the browser.
  for (const [label,change] of [
    ['旧稿无逐项数据及审核依据', data=>{
      delete data.job.result.draft_scope.claim_checks
      delete data.stage1_assessment
    }],
    ['审核依据已变', data=>{data.stage1_assessment.reviewed.result_digest='older'}],
    ['两个摘要均缺失', data=>{
      delete data.stage1_assessment.reviewed.result_digest
      delete data.stage1_assessment.current.result_digest
    }],
    ['自动分组预览', data=>{data.automatic_grouping=true}],
  ]) {
    // The workspace and advanced view each load the same revision.
    const snapshot=async route=>{
      const response = await route.fetch()
      const data = await response.json()
      change(data)
      await route.fulfill({response,json:data})
    }
    await page.route('**'+path,snapshot)
    try {
      await reopen(page)
      await expect(pending,label).toBeVisible()
    } finally {
      await page.unroute('**'+path,snapshot)
    }
  }
})

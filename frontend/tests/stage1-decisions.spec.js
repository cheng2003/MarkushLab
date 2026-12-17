import { expect, test } from '@playwright/test'
import { coreEdit } from './stage1-actions.js'

const headers = {'X-Markush-Request':'1'}
const trace = page => page.locator('details.input-assignment-trace')
const decisions = page => page.locator('details.assignment-decisions')
const button = (view, name) => view.getByRole('button', {name, exact:true})

async function openSample(page, name) {
  await page.goto('/')
  await page.getByLabel('账号', {exact:true}).fill('browser-test')
  await page.getByLabel('密码', {exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await button(page,'新建项目').last().click()
  await page.getByLabel('项目名称', {exact:true}).fill(name)
  await button(page,'创建项目').click()
  await expect(page.getByRole('heading', {name,exact:true})).toBeVisible()
  const project = await page.getByRole('option', {name,exact:true}).getAttribute('data-project')
  const root = '/api/projects/'+project
  const halogens = ['F','Cl','Br']
  const csv = ['id,SMILES', ...halogens.map((atom,i)=>`M${i+1},COC(=O)c1cc(${atom})ccc1OC`)].join('\n')
  const upload = await page.request.post(root+'/imports', {headers,
    multipart:{file:{name:'anisate.csv',mimeType:'text/csv',buffer:Buffer.from(csv)}}})
  expect(upload.ok()).toBeTruthy()
  const {batch_id} = await upload.json()
  const response = await page.request.post(root+'/revisions', {headers,data:{
    batch_id,stage:1,title:'取值保护',groups:[{
      name:'苯甲酸酯',core:'COC(=O)c1cc([*:5])ccc1OC',
      assignments:Object.fromEntries(halogens.map((atom,i)=>['M'+(i+1),[atom+'[*:5]']])),
    }],
  }})
  expect(response.ok()).toBeTruthy()
  const {revision_id} = await response.json()
  const detail = await readRevision(page,root,revision_id)
  expect(detail.assignment_decision_options.map(row=>row.action)).toEqual(['lock','lock','lock'])
  const lines = Object.fromEntries(detail.assignment_decision_options.map(({id,line})=>[id,line]))
  await page.reload()
  await expect(decisions(page)).toContainText('批量设置分子拆分结果')
  return {root,revision_id,lines}
}

async function readRevision(page,root,id) {
  const path = root+'/revisions/'+id
  let detail
  await expect.poll(async()=>{
    detail = await (await page.request.get(path)).json()
    return detail.job?.status
  }).toBe('done')
  return detail
}

async function decide(page,root,parent,control,action,lines) {
  const path = root+'/revisions/'+parent+'/assignment-decisions'
  const saved = page.waitForResponse(r=>r.url().endsWith(path) && r.request().method()==='POST')
  await control.click()
  const response = await saved
  const payload = response.request().postDataJSON()
  expect(payload.action).toBe(action)
  expect(payload.lines.slice().sort()).toEqual(lines.slice().sort())
  expect(response.status()).toBe(202)
  const {revision_id} = await response.json()
  expect(revision_id).not.toBe(parent)
  const detail = await readRevision(page,root,revision_id)
  expect(detail.revision.parent_id).toBe(parent)
  return detail
}

test('单行锁定保留到新版本，冲突不关闭表单，刷新后可以解锁', async ({page})=>{
  const {root,revision_id,lines} = await openSample(page,'拆分设置 · 锁定与解锁')
  const row = trace(page)
  await row.locator('> summary').click()
  const locked = await decide(page,root,revision_id,button(row,'锁定当前拆分结果'),'lock',[lines.M1])
  expect(locked.assignment_decisions).toMatchObject([{id:'M1',line:lines.M1,kind:'lock'}])
  await expect(decisions(page)).toContainText('已锁定拆分结果 1 条')
  await page.reload()
  await expect(decisions(page)).toContainText('已锁定拆分结果 1 条')
  const edit = button(page,'编辑通式与组合规则')
  if (!await edit.isVisible()) await page.getByText('更多操作',{exact:true}).click()
  await edit.click()
  const form = page.getByRole('dialog',{name:'编辑基础 Markush规则'})
  const title = form.getByLabel('草稿标题')
  await title.fill('保留决定的标题')
  await form.getByRole('textbox',{name:'带 R 位映射的骨架 SMILES',exact:true}).fill('COC(=O)c1ccccc1OC')
  const conflict = page.waitForResponse(r=>r.url().endsWith(root+'/revisions') && r.request().method()==='POST')
  await button(form,'另存新版本并核验').click()
  expect((await conflict).status()).toBe(409)
  await expect(form.getByRole('alert')).toContainText(/锁定|解锁/)
  await expect(title).toHaveValue('保留决定的标题')
  // Removing the last R port changes the field label even when the server rejects the save.
  const core = form.getByRole('textbox',{name:'固定结构 SMILES',exact:true})
  await expect(core).toHaveValue('COC(=O)c1ccccc1OC')
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(locked.revision.id)
  await core.fill(locked.revision.data.groups[0].core)
  const saved = page.waitForResponse(r=>r.url().endsWith(root+'/revisions') && r.request().method()==='POST')
  await button(form,'另存新版本并核验').click()
  const response = await saved
  expect(response.status()).toBe(202)
  const current = await readRevision(page,root,(await response.json()).revision_id)
  expect(current.assignment_decisions).toEqual(locked.assignment_decisions)
  await page.reload()
  await decisions(page).locator('> summary').click()
  await button(decisions(page),'定位编号 M1').click()
  await expect(row).toHaveAttribute('open','')
  await expect(row).toContainText('已锁定拆分结果')
  const cleared = await decide(page,root,current.revision.id,button(row,'解除锁定'),'clear',[lines.M1])
  expect(cleared.assignment_decisions).toEqual([])
  await expect(decisions(page)).toContainText('批量设置分子拆分结果')
  await page.reload()
  await row.locator('> summary').click()
  await expect(button(row,'锁定当前拆分结果')).toBeVisible()
})

test('按行号多选锁定、定位与解除，未勾选的分子保持原状', async ({page})=>{
  const {root,revision_id,lines} = await openSample(page,'拆分设置 · 批量处理')
  const list = decisions(page)
  await list.locator('> summary').click()
  await list.getByLabel('选择编号 M1 第 '+lines.M1+' 行').check()
  await list.getByLabel('选择编号 M3 第 '+lines.M3+' 行').check()
  const locked = await decide(page,root,revision_id,button(list,'锁定当前拆分结果（2 条）'),'lock',[lines.M1,lines.M3])
  expect(locked.assignment_decisions.map(row=>row.id).sort()).toEqual(['M1','M3'])
  await expect(list).toContainText('已锁定拆分结果 2 条')
  await list.locator('> summary').click()
  await button(list,'定位编号 M3').click()
  await expect(page.getByLabel('选择分子',{exact:true})).toHaveValue('M3')
  await expect(button(trace(page),'解除锁定')).toBeVisible()
  await list.getByLabel(/全选当前列表/).check()
  const cleared = await decide(page,root,locked.revision.id,button(list,'解除锁定（2 条）'),'clear',[lines.M1,lines.M3])
  expect(cleared.assignment_decisions).toEqual([])
  expect((await (await page.request.get(root)).json()).versions).toHaveLength(3)
})

test('待处理行支持单行和批量忽略上次拆分位置，撤销一行不会影响其余行', async ({page})=>{
  const {root,revision_id,lines} = await openSample(page,'拆分设置 · 不复用旧切口')
  const edit = await coreEdit(page,root+'/revisions/'+revision_id+'/core',{
    headers,data:{group:'苯甲酸酯',replacement:'COC(=O)c1ccccc1OC'},
  })
  expect(edit.ok()).toBeTruthy()
  const damaged = await readRevision(page,root,(await edit.json()).revision_id)
  expect(damaged.assignment_decision_options.map(row=>row.action)).toEqual(Array(3).fill('reject_history'))
  await page.reload()
  const row = trace(page), list = decisions(page)
  await row.locator('> summary').click()
  const first = await decide(page,root,damaged.revision.id,button(row,'忽略上次拆分位置'),'reject_history',[lines.M1])
  await expect(list).toContainText('忽略上次拆分位置 1 条')
  await list.locator('> summary').click()
  await list.getByLabel('选择分配结果列表').selectOption('reject_history')
  await list.getByLabel(/全选当前列表/).check()
  const all = await decide(page,root,first.revision.id,button(list,'忽略上次拆分位置（2 条）'),'reject_history',[lines.M2,lines.M3])
  expect(all.assignment_decisions).toHaveLength(3)
  await page.reload()
  await expect(list).toContainText('忽略上次拆分位置 3 条')
  await row.locator('> summary').click()
  const remaining = await decide(page,root,all.revision.id,button(row,'允许沿用上次拆分位置'),'clear',[lines.M1])
  expect(remaining.assignment_decisions.map(row=>row.id).sort()).toEqual(['M2','M3'])
})

test('锁定冲突的母核方案不能保存，可返回原画布', async ({page})=>{
  const {root,revision_id,lines} = await openSample(page,'拆分设置 · 母核冲突')
  await trace(page).locator('> summary').click()
  const locked = await decide(page,root,revision_id,button(trace(page),'锁定当前拆分结果'),'lock',[lines.M1])
  await expect(decisions(page)).toContainText('已锁定拆分结果 1 条')
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.locator('.draft-formula img').first().click()
  const editor = page.getByRole('dialog',{name:/编辑结构 · 式/})
  const save = button(editor,'保存并重新核算')
  await expect(save).toBeEnabled({timeout:30000})
  await button(editor,'通过 SMILES 载入结构').click()
  await editor.getByLabel('结构 SMILES').fill('COC(=O)c1ccccc1OC')
  await button(editor,'载入画布').click()
  await save.click()
  const comparison = page.getByRole('dialog',{name:'核对母核变化'})
  await expect(comparison.getByRole('alert')).toContainText(/锁定|解锁/)
  await expect(button(comparison,'按画布保存待核对稿')).toBeDisabled()
  await button(comparison,'返回画布').click()
  await expect(save).toBeEnabled()
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(locked.revision.id)
})

test('已审核稿可定位锁定的分子，不能设置或解除决定', async ({page})=>{
  const {root,revision_id,lines} = await openSample(page,'拆分设置 · 审核后只读')
  await trace(page).locator('> summary').click()
  const locked = await decide(page,root,revision_id,button(trace(page),'锁定当前拆分结果'),'lock',[lines.M1])
  const review = await page.request.post(root+'/revisions/'+locked.revision.id+'/review',{
    headers,data:{expected_result_digest:locked.stage1_assessment.current.result_digest},
  })
  expect(review.ok()).toBeTruthy()
  await page.reload()
  const list = decisions(page)
  await expect(list).toContainText('已锁定拆分结果 1 条')
  await list.locator('> summary').click()
  await button(list,'定位编号 M1').click()
  await expect(trace(page)).toContainText('已锁定拆分结果')
  await expect(list.getByRole('checkbox')).toHaveCount(0)
  await expect(button(trace(page),'解除锁定')).toHaveCount(0)
  await page.getByLabel('选择分子',{exact:true}).selectOption('M2')
  await trace(page).locator('> summary').click()
  await expect(trace(page)).toContainText('输入第 '+lines.M2+' 行')
  await expect(button(trace(page),'锁定当前拆分结果')).toHaveCount(0)
})

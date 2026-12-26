import { test, expect } from '@playwright/test'
import {openApproval,createProject as create,waitJob} from './fixtures/project.js'
import { confirmChange } from './stage1-actions.js'

const headers = { 'X-Markush-Request':'1' }
const button = (scope, name) => scope.getByRole('button', {name, exact:true})
const fail = route => route.fulfill({status:503, json:{detail:'测试服务暂不可用。'}})
const draftOf = page => page.getByRole('region', {name:'基础权利要求草稿', exact:true})

async function login(page) {
  await page.goto('/')
  await page.getByLabel('账号',{exact:true}).fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
}

async function createProject(page, name) {
  return '/api/projects/'+await create(page,name)
}

async function sample(page, name, {history=false, incomplete=false, named=false}={}) {
  await login(page)
  const root = await createProject(page,name)
  const imported = await page.request.post(root+'/imports?start=validate_only',{headers,multipart:{file:{
    name:'version.csv', mimeType:'text/csv',
    buffer:Buffer.from('id,SMILES\nA,N#Cc1ccc(F)cc1\nB,N#Cc1ccc(Cl)cc1\n'+(incomplete?'C,\n':'')),
  }}})
  expect(imported.ok()).toBe(true)
  const {batch_id} = await imported.json()
  const assignments = {A:['F[*:1]']}
  if (!incomplete) assignments.B = ['Cl[*:1]']
  const core = named ? 'N#Cc1ccc([*:1])cc1 |$;;;;;;环A;;$|' : 'N#Cc1ccc([*:1])cc1'
  async function save(title,parent_id) {
    const response = await page.request.post(root+'/revisions',{headers,data:{
      stage:1, batch_id, parent_id, title, groups:[{name:'G',core,assignments}],
    }})
    const saved = response.status()===409 ? await confirmChange(page,response,headers) : response
    expect(saved.ok(),await saved.text()).toBe(true)
    const {revision_id} = await saved.json()
    const path = root+'/revisions/'+revision_id
    await expect.poll(async()=> (await (await page.request.get(path)).json()).job.status).toBe('done')
    return {path,id:revision_id,short:revision_id.slice(0,8)}
  }
  const first = await save('历史样本')
  const current = history ? await save('标题修订后',first.id) : first
  await page.reload()
  await button(page,'版本记录').click()
  await page.locator('[data-version="'+current.id+'"]').click()
  await expect(page.locator('.revision-identity, .revision-review')).toHaveCount(0)
  await expect(draftOf(page).getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',new RegExp(current.id+'/word'))
  return {root,current,first}
}

test('项目列表与项目详情失败时可重试，点击相同项目同样可恢复',async({page},info)=>{
  await page.route('**/api/projects',fail,{times:1})
  await login(page)
  const error = page.getByRole('alert')
  await expect(error).toContainText('测试服务暂不可用。')
  await expect(page.getByText('工作台在线')).toHaveCount(0)
  await button(error,'刷新项目').click()
  const name = '重试同项目'
  const root = await createProject(page,name)
  await page.route('**'+root+'/workspace',fail,{times:1})
  await page.reload()
  await expect(error).toContainText('测试服务暂不可用。')
  await expect(page.getByText('正在加载项目…')).toHaveCount(0)
  await expect(page.getByText('工作台在线')).toHaveCount(0)
  await page.screenshot({path:info.outputPath('project-retry.png')})
  await button(page,'切换项目').click()
  await page.getByRole('dialog',{name:'切换项目'}).getByText(name,{exact:true}).click()
  await expect(button(page,'选择文件')).toBeVisible()
  await expect(error).toHaveCount(0)
  await expect(page.locator('.stage-track')).toHaveCount(0)
  await button(page,'项目管理').click()
  await expect(button(page,'成员权限')).toHaveCount(0)
  await expect(button(page,'删除项目')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(button(page,'删除项目')).toHaveCount(0)
})

test('历史版本读取中和失败后不能编辑、复核或导出前一版，支持重试和返回',async({page},info)=>{
  const {current,first}=await sample(page,'历史版本隔离',{history:true})
  const draft=draftOf(page)
  async function unavailable() {
    await expect(draft).toHaveCount(0)
    await expect(page.getByRole('link',{name:/导出.*Word/})).toHaveCount(0)
    await expect(button(page,'修改通式结构')).toHaveCount(0)
    await expect(button(page,'确认本版本')).toHaveCount(0)
    await expect(button(page,'带差异确认')).toHaveCount(0)
  }
  let release
  const held=new Promise(resolve=>{release=resolve})
  await page.route('**'+first.path,async route=>{ await held; await fail(route) },{times:1})
  await button(page,'版本记录').click()
  await page.getByRole('button',{name:/历史样本/}).click()
  try {
    await expect(page.getByText('正在打开历史稿…')).toBeVisible()
    await unavailable()
  } finally { release() }
  const error=page.getByRole('alert')
  await expect(error).toContainText('历史版本加载失败')
  await expect(page.getByText('工作台在线')).toHaveCount(0)
  await unavailable()
  await page.screenshot({path:info.outputPath('history-error.png')})
  await button(error,'重试').click()
  await expect(page.getByText('历史稿 · 只读')).toBeVisible()
  const link=draft.getByRole('link',{name:/导出.*Word/})
  await expect(link).toHaveAttribute('href',new RegExp(first.id+'/word'))
  await page.route('**'+current.path,fail,{times:1})
  await button(page,'返回当前稿').click()
  await expect(error).toContainText('当前稿加载失败')
  await unavailable()
  await button(error,'返回已载入版本').click()
  await expect(page.getByText('历史稿 · 只读')).toBeVisible()
  await expect(link).toHaveAttribute('href',new RegExp(first.id+'/word'))
  await button(page,'返回当前稿').click()
  await expect(page.getByText('历史稿 · 只读')).toHaveCount(0)
  await expect(link).toHaveAttribute('href',new RegExp(current.id+'/word'))
})

test('未分配的输入与原始结构缺失导致未评估分开计数，不能显示为全批分配结果通过',async({page},info)=>{
  await sample(page,'未分配分配结果',{incomplete:true})
  const draft=draftOf(page)
  await expect(draft.getByRole('button',{name:/核验详情.*未分配 1 条/})).toBeVisible()
  const checks=draft.getByRole('region',{name:'核验详情'})
  await expect(checks).toContainText('变量分配 · 未分配 1 条，位置未评估 1 条')
  await expect(checks).not.toContainText('变量分配 · 通过')
  await expect(draft.getByText(/^结构核验通过/)).toHaveCount(0)
  await checks.screenshot({path:info.outputPath('unassigned.png')})
})

test('恢复历史版已保存但读取项目失败时，显示回执并避免重复提交或旧版导出',async({page})=>{
  const {root,first} = await sample(page,'版本保存后断线',{history:true})
  await button(page,'版本记录').click()
  await page.getByRole('button',{name:/历史样本/}).click()
  await button(page,'按此版恢复为新版本').click()
  const before=await (await page.request.get(root)).json()
  const restore=page.getByRole('dialog',{name:'恢复历史版本'})
  await expect(restore).toContainText('全组')
  await expect(restore).toContainText('待确认')
  await expect(restore).toContainText('browser-test')
  await page.route('**'+root+'/workspace',fail,{times:1})
  const [response]=await Promise.all([
    page.waitForResponse(r=>r.url().includes(first.path+'/restore?')),
    button(page,'确认恢复').click(),
  ])
  expect(response.ok()).toBe(true)
  const {revision_id}=await response.json()
  const notice=page.getByRole('alert')
  await expect(notice).toContainText('已保存，无需重复保存')
  await expect(draftOf(page)).toHaveCount(0)
  await expect(button(page,'确认恢复')).toHaveCount(0)
  await button(notice,'重试').click()
  await openApproval(page)
  await expect(page.locator('.revision-identity, .revision-review')).toHaveCount(0)
  await expect(draftOf(page).getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',new RegExp(revision_id+'/word'))
  const after=await (await page.request.get(root)).json()
  expect(after.versions).toHaveLength(before.versions.length+1)
})

for (const named of [false,true]) {
  const format=named?'images':'chemdraw'
  test('Word 返回 '+format+' 时真实展示导出格式和复核状态',async({page},info)=>{
    const {current}=await sample(page,'导出核对 '+format,{named})
    const draft=draftOf(page)
    await expect(draft.getByRole('button',{name:/^结构核验通过/})).toBeVisible()
    await expect(page.locator('.revision-identity, .revision-review')).toHaveCount(0)
    let state='待核对稿'
    if (!named) {
      const {stage1_assessment}=await (await page.request.get(current.path)).json()
      const reviewed=await page.request.post(current.path+'/review',{headers,data:{
        expected_result_digest:stage1_assessment.current.result_digest,
      }})
      expect(reviewed.ok()).toBe(true)
      await page.reload()
      await button(page,'版本记录').click()
      await page.locator('[data-version="'+current.id+'"]').click()
      state='已确认稿'
    }
    const [response,download]=await Promise.all([
      page.waitForResponse(r=>r.url().includes(current.path+'/word?')),
      page.waitForEvent('download'),
      draft.getByRole('link',{name:'导出'+state+' Word'}).click(),
    ])
    expect(response.headers()['x-markush-word-format']).toBe(format)
    expect(download.suggestedFilename()).toContain(current.short)
    await expect(draft.getByRole('status')).toHaveText((named?'已导出图片版 Word':'已导出含 ChemDraw 对象的 Word')+' · '+state)
    await page.screenshot({path:info.outputPath(format+'.png')})
  })
}

test('另一批次的历史分子晚到，不覆盖当前稿已选择的编号', async ({page}) => {
  const {root,first} = await sample(page,'跨批次读取历史分子')
  const original = await (await page.request.get(first.path)).json()
  const oldBatch = original.revision.batch_id
  // Reproduce a legacy project with revisions from more than one batch.
  // The current validate-only import intentionally rejects a second input.
  const imported = await page.request.post(root+'/imports?auto_draft=false',{headers,multipart:{file:{
    name:'next.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nX,N#Cc1ccc(F)cc1\nY,N#Cc1ccc(Br)cc1\n'),
  }}})
  expect(imported.ok()).toBeTruthy()
  const {batch_id,job_id} = await imported.json()
  await waitJob(page,root,job_id)
  expect(batch_id).not.toBe(oldBatch)
  const head = async () => (await (await page.request.get(root)).json()).project.head_id
  const response = await page.request.post(root+'/revisions',{headers,data:{
    stage:1,batch_id,parent_id:await head(),title:'另一批的当前稿',
    groups:[{name:'G',core:'N#Cc1ccc([*:1])cc1',assignments:{X:['F[*:1]'],Y:['Br[*:1]']}}],
  }})
  const saved = response.status()===409 ? await confirmChange(page,response,headers) : response
  expect(saved.ok(),await saved.text()).toBeTruthy()
  const {revision_id} = await saved.json()
  await expect.poll(async () => (await (await page.request.get(root+'/revisions/'+revision_id)).json()).job.status).toBe('done')
  await page.reload()
  await button(page,'版本记录').click()
  await page.locator('[data-version="'+revision_id+'"]').click()
  const molecule = page.getByLabel('选择分子',{exact:true})
  await expect(molecule).toBeVisible()

  const path = '**'+root+'/batches/'+oldBatch
  let release
  const gate = new Promise(resolve => {release=resolve})
  await page.route(path,async route => {
    const source = await route.fetch()
    await gate
    await route.fulfill({response:source})
  },{times:1})
  const late = page.waitForResponse(path)
  try {
    await button(page,'版本记录').click()
    await page.getByRole('button',{name:/历史样本/}).click()
    await expect(page.getByText('正在读取历史批次…')).toBeVisible()
    await button(page,'返回当前稿').click()
    await expect(page.getByText('历史稿 · 只读')).toHaveCount(0)
    await molecule.selectOption('Y')
    await expect(molecule).toHaveValue('Y')
  } finally {
    release()
  }
  expect((await late).ok()).toBeTruthy()
  await expect(molecule.locator('option')).toHaveCount(2)
  await expect(molecule).toHaveValue('Y')
  await expect(draftOf(page).getByRole('link',{name:/导出.*Word/})).toHaveAttribute('href',new RegExp(revision_id+'/word'))
  expect(await head()).toBe(revision_id)
})

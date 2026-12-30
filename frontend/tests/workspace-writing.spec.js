import {openSavedDraft} from './fixtures/saved-draft.js'
import {beginProvided as begin} from './fixtures/workspace-import.js'
import {test,expect} from '@playwright/test'
import {readFile} from 'node:fs/promises'

const onlineMergeCheck=process.env.MARKUSH_SYNTHETIC_ADVICE==='1'&&process.env.MARKUSH_LOCAL_ONLY==='0'&&
  !process.env.MARKUSH_BROWSER_DATA&&process.env.MARKUSH_WORKSPACE_AGENT_MERGE==='0'
test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1'&&!onlineMergeCheck,'Isolated workspace only')
test.use({viewport:{width:1440,height:900}})
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const input=(page,name)=>page.getByLabel(name,{exact:true})
const matrix=page=>page.getByRole('table',{name:'取代基结构矩阵'})

async function match(page) {
  await button(page,'预览匹配结果').click()
  const save=button(page,'批量提取取代基并建稿')
  const check=button(page,'检查保存影响')
  await expect(save.or(check).first()).toBeVisible()
  if(await save.isVisible())await save.click()
  else {
    await check.click()
    await button(page,'批量提取取代基并建稿').click()
  }
  await expect(matrix(page)).toBeVisible()
}


const step=(page,name)=>page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:new RegExp(name)})
const supply=async(page,core)=>{
  await input(page,'粘贴通式文本').fill(core)
  await button(page,'识别并预览').click()
}

test('八条同批从六条唯一还原补入 X，保留待确认编号并完成归属',async({page},info)=>{
  const inputs=['C','CC','CCC','CCCC','CCCCC','CCCCCC'].map(side=>side+'Oc1cc(F)ccc1')
  inputs.push('Fc1cccc(OCCC(C)(C)COc2cccc(F)c2)c1','COc1nc(F)ccc1')
  const {issues,head}=await begin(page,info,'ID,SMILES\n'+inputs.map((s,i)=>'D'+(i+1)+','+s).join('\n')+'\n')
  await supply(page,'[*:1]Oc1cc(F)ccc1')
  await button(page,'预览匹配结果').click()
  await button(page,'全部工具').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 6 条')
  await expect(page.locator('.drawing-totals')).toContainText('暂未匹配 1 条')
  await expect(page.getByText(/可新增 D8/)).toContainText('D7')
  await page.screenshot({path:info.outputPath('six-one-one.png')})
  await button(page,'试用 X1 方案').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 7 条')
  expect(await head()).toBeNull()
  await page.getByRole('button',{name:/^(查看|检查)保存影响$/}).click()
  await button(page,'批量提取取代基并建稿（7 条）').click()
  await expect(matrix(page)).toBeVisible()
  await button(page,'拆分方式待确认 1').click()
  await expect(matrix(page).locator('tbody tr')).toContainText('D7')
  await button(page,'选择拆分方式 · 2 种').click()
  await input(page,'方案 1').check()
  await input(page,'方案 2').check()
  await button(page,'预览拆分影响').click()
  await button(page,'确认拆分并保存新版本').click()
  await expect(page.locator('.v2-stats')).toContainText('8 / 8')
  await page.screenshot({path:info.outputPath('eight.png')})
  expect(issues).toEqual([])
})

test('筛选后从原表选中编号继续核对，不自动跳到第一行',async({page},info)=>{
  const {issues}=await begin(page,info,'ID,SMILES\nS1,COc1ccc(F)cc1\nS2,CCOc1ccc(F)cc1\n')
  await supply(page,'[*:1]Oc1ccc(F)cc1')
  await match(page)
  await button(matrix(page),'S1').click()
  const query=page.getByRole('searchbox',{name:'核对编号'})
  await query.fill('S2')
  await expect(page.getByText(/已选编号不在当前筛选结果中/)).toBeVisible()
  await expect(button(page,'核对第一条结果')).toHaveCount(0)
  await button(matrix(page),'S2').click()
  await expect(matrix(page).locator('tr[aria-selected=true]')).toContainText('S2')
  await query.fill('S1')
  await query.press('Enter')
  await expect(matrix(page).locator('tr[aria-selected=true]')).toContainText('S1')
  expect(issues).toEqual([])
})

test('从正文查看原编号、改名回到来源段落，手改定义独立复核与导出',async({page},info)=>{
  const {issues}=await begin(page,info,'ID,SMILES\nS1,COc1ccc(F)cc1\nS2,CCOc1ccc(F)cc1\n')
  await supply(page,'[*:1]Oc1ccc(F)cc1')
  await match(page)
  await openSavedDraft(page)
  await button(page,'查看 R1 实际取值').first().click()
  await page.locator('.wd-source button').filter({hasText:'S2'}).click()
  await expect(button(page,'返回正文原位置')).toBeVisible()
  await button(page,'变量操作').click()
  await button(page,'变量改名').click()
  await input(page,'新名称').fill('Ra')
  await button(page,'预览变量改名').click()
  await button(page,'确认改名并保存新版本').click()
  await expect(page.locator('.wd-anchor')).toContainText('Ra')
  await button(page,'编辑取值文字').click()
  const value=await input(page,'人工正文').inputValue()
  await input(page,'人工正文').fill(value.replace('选自','仅可选自'))
  await button(page,'保存段落').click()
  await expect(page.locator('.wd-notes')).toContainText('文字改动涉及 2 条待复核')
  await expect(page.locator('.wd-notes')).toContainText('整稿还原 2 / 2')
  await expect(page.locator('.wd-notes')).toContainText('系统正文覆盖 2 / 2')
  await page.screenshot({path:info.outputPath('edited-definition.png')})
  await button(page,'导出设置').click()
  await input(page,'指定变量的实际取值').check()
  await input(page,'核对结果及结构对应表').check()
  await expect(page.locator('.wd-appendix tbody tr')).toHaveCount(2)
  await page.screenshot({path:info.outputPath('writing.png')})
  await expect(button(page,'导出正文核对表')).toHaveCount(0)
  await expect(button(page,'只导出正文，不含核对表')).toHaveCount(0)
  const sections=['通式结构图','完整通式定义','指定变量的实际取值']
  async function exportSelected(name,expected) {
    const [file,request]=await Promise.all([
      page.waitForEvent('download'),
      page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/word')),
      page.getByRole('link',{name:/^导出.*Word$/}).click(),
    ])
    expect(request.postDataJSON().sections.sort()).toEqual(expected)
    expect((await readFile(await file.path())).subarray(0,2).toString()).toBe('PK')
    await file.saveAs(info.outputPath(name+'.docx'))
  }
  await exportSelected('正文含核对表',['actual','audit','definition','figures'])
  for(const label of sections)await input(page,label).uncheck()
  await exportSelected('导出正文核对表',['audit'])
  for(const label of sections)await input(page,label).check()
  await input(page,'核对结果及结构对应表').uncheck()
  await expect(page.locator('.wd-appendix')).toHaveCount(0)
  await exportSelected('只导出正文，不含核对表',['actual','definition','figures'])
  expect(issues).toEqual([])
})

test('在原位确认原子标签，按 O 与 S 整批匹配',async({page},info)=>{
  const {issues,head}=await begin(page,info,'ID,SMILES\nA,Fc1ccc(OCC)cc1\nB,Fc1ccc(SCC)cc1\n')
  await supply(page,'Fc1ccc([Y1]C[R1])cc1')
  await input(page,'变量含义').selectOption('hetero')
  await expect(button(page,'预览匹配结果')).toBeDisabled()
  await button(page,'核验 1 处变量设置').click()
  await expect(page.getByText('Y1 → X1')).toBeVisible()
  await page.screenshot({path:info.outputPath('sites.png')})
  expect(await head()).toBeNull()
  await match(page)
  await expect(page.locator('.v2-stats')).toContainText('2 / 2')
  expect(issues).toEqual([])
})

test('点选分叉两键，确认两个子变量与同类跳过原因',async({page},info)=>{
  const {issues}=await begin(page,info,'ID,SMILES\nA,CC(C)COc1ccc(F)cc1\nB,CC(C)COc1ccc(F)cc1\nC,CCC(C)COc1ccc(F)cc1\n')
  await supply(page,'[*:1]Oc1ccc(F)cc1')
  await match(page)
  await expect(page.getByRole('img',{name:'原始分子 C',exact:true})).toBeVisible()
  await expect(page.locator('.ws-inspector')).toContainText('手性或双键构型')
  await expect(button(page,'拆分为多个变量')).toHaveCount(0)
  await button(page,'核对 A R1 手绘通式 1').click()
  const req=page.waitForResponse(r=>r.url().endsWith('/workspace/cuts'))
  await button(page,'拆分为多个变量').click()
  const packet=await (await req).json()
  await input(page,'多键连续拆分').check()
  for(const [i,o] of packet.choices.entries())if(o.right.heavy===1)await button(page,'选择切分位置 '+(i+1)).click()
  await page.getByText('同一通式下近端片段相同、切分位置唯一的分子').click()
  await button(page,'预览调整影响').click()
  await expect(page.locator('.ws-impact')).toContainText('分支有多种可还原')
  await expect(page.locator('.ws-part').filter({hasText:'接 R1'})).toHaveCount(2)
  await page.getByRole('dialog').screenshot({path:info.outputPath('branch.png')})
  await button(page,'确认切分并另存新版').click()
  await expect(button(page,'调整切分位置')).toBeVisible()
  await expect(page.locator('.ws-inspector')).toContainText('缺少唯一的来源映射')
  await button(page,'调整切分位置').click()
  await expect(page.getByAltText('切分位置候选图')).toBeVisible()
  await page.screenshot({path:info.outputPath('branch-reopened.png')})
  expect(issues).toEqual([])
})

test('合并通式，保留固定例外，取消和确认保存',async({page},info)=>{
  const mols=['Fc1ccc(OC)cc1','Clc1ccc(OC)cc1','Brc1ccc(OC)cc1','CCO']
  const {issues,root,head}=await begin(page,info,'ID,SMILES\n'+mols.map((m,i)=>'S'+i+','+m).join('\n')+'\n')
  const batch=(await (await page.request.get(root)).json()).project.batch_id
  const headers={'X-Markush-Request':'1'}
  const save=await page.request.post(root+'/revisions',{headers,data:{title:'合成固定结构',batch_id:batch,stage:1,
    groups:mols.map((core,i)=>({name:'系列'+(i+1),core,assignments:{['S'+i]:[]}}))}})
  expect(save.ok()).toBeTruthy()
  const {revision_id,job_id}=await save.json()
  await expect.poll(async()=>(await (await page.request.get(root+'/jobs/'+job_id)).json()).status).toBe('done')
  const lock=await page.request.post(root+'/revisions/'+revision_id+'/assignment-decisions',{headers,data:{action:'lock',lines:[5]}})
  expect(lock.ok()).toBeTruthy()
  const prior=await head()
  await page.reload()
  await step(page,'通式设计').click()
  await button(page,'合并通式').click()
  const merging=page.getByRole('dialog',{name:'合并通式'})
  await expect(merging.getByRole('checkbox',{name:/请 Agent 比较/})).toHaveCount(0)
  await button(merging,'取消').click()
  await expect(merging).toHaveCount(0)
  expect(await head()).toBe(prior)
  await step(page,'取代基核对').click()
  const discarded=[]
  const applied=[]
  page.on('request',request=>{
    if(request.url().endsWith('/previews/discard'))discarded.push(request.postDataJSON().preview_id)
    if(request.url().endsWith('/changes/apply'))applied.push(request.postDataJSON().preview_id)
  })
  const plan=async()=>{
    const response=page.waitForResponse(r=>r.url().endsWith('/workspace/merge'))
    await button(page,'合并通式').click()
    await button(page,'试算合并影响').click()
    await expect(button(page,'确认合并并保存新版本')).toBeEnabled({timeout:35000})
    const ids=(await (await response).json()).choices.map(c=>c.preview_id)
    expect(ids.length).toBeGreaterThan(0)
    return ids
  }
  const first=await plan()
  await page.getByRole('dialog').screenshot({path:info.outputPath('merge.png')})
  await page.keyboard.press('Escape')
  expect(await head()).toBe(prior)
  await expect.poll(()=>discarded).toEqual(expect.arrayContaining(first))
  expect(applied).toEqual([])
  const expired=await plan()
  await page.route('**/changes/apply',route=>route.fulfill({
    status:409,json:{detail:'预览过期，请重新试算。'},
  }),{times:1})
  await button(page,'确认合并并保存新版本').click()
  await expect(page.getByRole('alert')).toContainText('预览过期')
  expect(await head()).toBe(prior)
  expect(expired).toContain(applied[0])
  await expect(button(page,'确认合并并保存新版本')).toHaveCount(0)
  await page.keyboard.press('Escape')
  const fresh=await plan()
  await button(page,'确认合并并保存新版本').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(await head()).not.toBe(prior)
  expect(applied).toHaveLength(2)
  expect(fresh).toContain(applied[1])
  expect(discarded).not.toContain(applied[1])
  expect(issues).toEqual([])
})

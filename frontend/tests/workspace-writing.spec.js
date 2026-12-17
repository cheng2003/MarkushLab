import {test,expect} from '@playwright/test'
import {readFile} from 'node:fs/promises'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Isolated workspace only')
test.use({viewport:{width:1440,height:900}})
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const input=(page,name)=>page.getByLabel(name,{exact:true})
const matrix=page=>page.getByRole('table',{name:'取代基结构矩阵'})

async function begin(page,info,csv) {
  const issues=[]
  page.on('pageerror',e=>issues.push(e.message))
  page.on('request',request=>{
    if(/^https?:/.test(request.url())&&new URL(request.url()).hostname!=='127.0.0.1')issues.push('Non-local request')
  })
  await page.goto('/')
  await input(page,'账号').fill('browser-test')
  await input(page,'密码').fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await button(page,'新建项目').click()
  await page.getByPlaceholder('输入项目名称').fill(info.title)
  await button(page,'创建项目').click()
  await expect(page.getByText('导入后保存在当前项目。',{exact:false})).toBeVisible()
  const receipt=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  if(csv) await input(page,'导入清单').setInputFiles({name:'series.csv',mimeType:'text/csv',buffer:Buffer.from(csv)})
  else await button(page,'载入 8 条合成示例').click()
  const root=new URL((await receipt).url()).pathname.split('/imports')[0]
  const head=async()=>(await (await page.request.get(root)).json()).project.head_id
  await button(page,'导入或粘贴通式').click()
  return {issues,head,root}
}

async function match(page) {
  await button(page,'确认通式并匹配整批').click()
  const save=button(page,'确认保存拆分结果')
  const check=button(page,'保存前检查改动')
  await expect(save.or(check).first()).toBeVisible()
  if(await save.isVisible())await save.click()
  else {
    await check.click()
    await button(page,'确认保存新版本').click()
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
  await button(page,'确认通式并匹配整批').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 6 条')
  await expect(page.locator('.drawing-totals')).toContainText('暂未匹配 1 条')
  await expect(page.getByText(/本轮新增 D8/)).toContainText('D7')
  await page.screenshot({path:info.outputPath('six-one-one.png')})
  await button(page,'用第 1 轮方案重新预览整批').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 7 条')
  expect(await head()).toBeNull()
  await button(page,'保存前检查改动').click()
  await button(page,'确认保存新版本').click()
  await expect(matrix(page)).toBeVisible()
  await button(page,'多种归属待确认 1').click()
  await expect(matrix(page).locator('tbody tr')).toContainText('D7')
  await button(page,'比较取代基归属 · 2 种').click()
  await input(page,'方案 1').check()
  await input(page,'方案 2').check()
  await button(page,'预览归属影响').click()
  await button(page,'确认归属并保存新版本').click()
  await expect(page.locator('.v2-stats')).toContainText('8 / 8')
  await page.screenshot({path:info.outputPath('eight.png')})
  expect(issues).toEqual([])
})

test('从正文查看原编号、改名回到来源段落，手改定义独立复核与导出',async({page},info)=>{
  const {issues}=await begin(page,info,'ID,SMILES\nS1,COc1ccc(F)cc1\nS2,CCOc1ccc(F)cc1\n')
  await supply(page,'[*:1]Oc1ccc(F)cc1')
  await match(page)
  await step(page,'正文与导出').click()
  await button(page,'查看 R1 实际取值').first().click()
  await page.locator('.wd-source button').filter({hasText:'S2'}).click()
  await expect(button(page,'返回正文原位置')).toBeVisible()
  await button(page,'修改变量名称').click()
  await input(page,'新名称').fill('Ra')
  await button(page,'预览变量改名').click()
  await button(page,'确认改名并保存新版本').click()
  await expect(page.locator('.wd-anchor')).toContainText('Ra')
  await button(page,'修改 Ra 定义').click()
  const value=await input(page,'人工正文').inputValue()
  await input(page,'人工正文').fill(value.replace('选自','仅可选自'))
  await button(page,'保存段落').click()
  await expect(page.locator('.wd-notes')).toContainText('与核验依据一致 0 / 2')
  await button(page,'导出设置').click()
  await input(page,'指定变量的实际取值').check()
  await input(page,'核对结果及结构对应表').check()
  await expect(page.locator('.wd-appendix tbody tr')).toHaveCount(2)
  await page.screenshot({path:info.outputPath('writing.png')})
  for(const name of ['单独导出核对表','只导出正文，不含核对表']){
    const waiting=page.waitForEvent('download')
    await button(page,name).click()
    const file=await waiting
    expect((await readFile(await file.path())).subarray(0,2).toString()).toBe('PK')
    await file.saveAs(info.outputPath(name+'.docx'))
  }
  expect(issues).toEqual([])
})

test('在原位确认原子标签，按 O 与 S 整批匹配',async({page},info)=>{
  const {issues,head}=await begin(page,info,'ID,SMILES\nA,Fc1ccc(OCC)cc1\nB,Fc1ccc(SCC)cc1\n')
  await supply(page,'Fc1ccc([Y1]C[R1])cc1')
  await input(page,'变量含义').selectOption('hetero')
  await expect(button(page,'确认通式并匹配整批')).toBeDisabled()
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
  const req=page.waitForResponse(r=>r.url().endsWith('/workspace/cuts'))
  await button(page,'点键拆分为相连变量').click()
  const packet=await (await req).json()
  await input(page,'多键连续拆分').check()
  for(const [i,o] of packet.choices.entries())if(o.right.heavy===1)await button(page,'选择切口 '+(i+1)).click()
  await page.getByText('同一通式下近端片段相同、切口唯一的分子').click()
  await button(page,'预览调整影响').click()
  await expect(page.locator('.ws-impact')).toContainText('分支有多种可还原')
  await expect(page.locator('.ws-part').filter({hasText:'接 R1'})).toHaveCount(2)
  await page.getByRole('dialog').screenshot({path:info.outputPath('branch.png')})
  await button(page,'确认切口并保存新版本').click()
  await expect(button(page,'重新调整切口')).toBeVisible()
  expect(issues).toEqual([])
})

test('比较相似骨架，保留固定例外，取消和确认保存',async({page},info)=>{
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
  await step(page,'取代基核对').click()
  const plan=async()=>{
    await button(page,'比较相似骨架').click()
    await button(page,'试算合并影响').click()
    await expect(button(page,'确认合并并保存新版本')).toBeEnabled({timeout:35000})
  }
  await plan()
  await page.getByRole('dialog').screenshot({path:info.outputPath('merge.png')})
  await page.keyboard.press('Escape')
  expect(await head()).toBe(prior)
  await plan()
  await button(page,'确认合并并保存新版本').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(await head()).not.toBe(prior)
  expect(issues).toEqual([])
})

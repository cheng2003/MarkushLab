import {test,expect} from '@playwright/test'
import {openProject,waitJob,downloadWord} from './fixtures/project.js'
import {pdf} from './fixtures/pdf.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Synthetic local workspace only')
test.use({viewport:{width:1366,height:768},actionTimeout:14000})
const headers={'X-Markush-Request':'1'}
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const step=(page,name)=>page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:new RegExp(name)})
const dialog=(page,name)=>page.getByRole('dialog',{name,exact:true})
async function request(page,path,options){
  const response=await page.request.post(path,{headers,...options})
  expect(response.ok(),await response.text()).toBeTruthy()
  return response.json()
}
async function baseDraft(page,info,kind){
  const problems=[]
  page.on('pageerror',e=>problems.push(e.message))
  page.on('request',r=>{if(/^https?:/.test(r.url())&&new URL(r.url()).hostname!=='127.0.0.1')problems.push('Non-local request')})
  const root='/api/projects/'+await openProject(page,info.title)
  const project=async()=> (await page.request.get(root)).json()
  const {batch_id}=await request(page,root+'/imports?start=validate_only',{multipart:{file:{
    name:'scope.csv',mimeType:'text/csv',buffer:Buffer.from('ID,SMILES\nA,COc1ccc(F)cc1\nB,CCOc1ccc(F)cc1\n'),
  }}})
  const {revision_id,job_id}=await request(page,root+'/revisions',{data:{stage:1,title:'初稿',batch_id,
    groups:[{name:'醚',core:'[*:1]Oc1ccc(F)cc1',assignments:{A:['C[*:1]'],B:['CC[*:1]']}}]}})
  await waitJob(page,root,job_id)
  await request(page,root+'/revisions/'+revision_id+'/review',{data:{}})
  const doc=await request(page,root+'/documents',{multipart:{kind,title:'合成原件',file:{
    name:'reference.pdf',mimeType:'application/pdf',buffer:pdf(['Claim 1. An alkoxy compound.']),
  }}})
  if(doc.job_id)await waitJob(page,root,doc.job_id)
  else expect(doc.reused).toBe(true)
  await expect.poll(async()=> (await project()).documents.find(d=>d.id===doc.document_id)?.status).toBe('ready')
  await page.reload()
  await expect(page.getByRole('heading',{name:info.title,exact:true})).toBeVisible()
  return {root,project,base:revision_id,problems,doc:doc.document_id}
}

async function layout(page,info,filename){
  for(const [width,height] of [[1280,720],[1366,768],[1440,900],[1920,1080]]){
    await page.setViewportSize({width,height})
    const bounds=await page.evaluate(()=>({
      width:document.documentElement.scrollWidth,
      bottom:document.querySelector('.v2-steps').getBoundingClientRect().bottom+window.scrollY,
    }))
    expect(bounds.width).toBeLessThanOrEqual(width)
    expect(bounds.bottom).toBeLessThanOrEqual(110)
    if(width===1366)await page.screenshot({path:info.outputPath(filename+'.png')})
  }
  await page.setViewportSize({width:1366,height:768})
}

test('同一原件补录证据后旧预览不能继续修订，重跑对照可见新命中',async({page},info)=>{
  const {problems}=await baseDraft(page,info,'prior')
  await button(page,'现有技术对照').click()
  await expect(step(page,'差异分析')).not.toContainText('下一步')
  await page.getByRole('checkbox',{name:/纳入对照/}).check()
  await button(page,'开始对照').click()
  await expect(page.locator('.prior-result')).toContainText('改前明确命中 0 条')
  await step(page,'对照材料').click()
  await page.locator('.st-choice button').first().click()
  await button(page,'录入结构证据').click()
  const form=page.getByRole('dialog')
  await form.locator('[name=label]').fill('实施例一')
  await form.locator('[name=excerpt]').fill('Synthetic evidence A')
  await form.getByLabel('已确认的具体结构 SMILES').fill('COc1ccc(F)cc1')
  await button(form,'保存证据').click()
  await expect(button(page,'重新对照')).toBeEnabled()
  await page.screenshot({path:info.outputPath('evidence-changed.png')})
  await step(page,'修订建议').click()
  await expect(button(page,'填写理由并另存')).toHaveCount(0)
  await expect(page.getByText(/旧结果已失效/)).toBeVisible()
  await step(page,'差异分析').click()
  await expect(page.locator('.prior-result')).toHaveCount(0)
  await button(page,'重新对照').click()
  await expect(page.locator('.prior-result')).toContainText('改前明确命中 1 条')
  await page.screenshot({path:info.outputPath('evidence-current.png')})
  expect(problems).toEqual([])
})

test('确认基础稿直接对照，材料变动使试算失效，另存不产生分层稿',async({page},info)=>{
  const {base,root,project,problems,doc}=await baseDraft(page,info,'prior')
  await button(page,'现有技术对照').click()
  await expect(page.locator('.pj-actions')).toContainText('来源基础稿')
  await button(page,'选择来源稿').click()
  await expect(page.locator('.list-link')).toHaveCount(1)
  await page.locator('.list-link[data-version="'+base+'"]').click()
  await expect(button(page,'开始对照')).toBeDisabled()
  await page.getByRole('checkbox',{name:/纳入对照/}).check()
  await layout(page,info,'direct-materials')
  await button(page,'开始对照').click()
  await expect(page.locator('.prior-result')).toHaveCount(1)
  await button(page,'查看修订建议').click()
  await expect(button(page,'填写理由并另存')).toBeEnabled()
  await request(page,root+'/documents/'+doc+'/evidence',{data:{
    page:1,section:'example',label:'新增依据',excerpt:'Supplemental evidence for this test only.',smiles:'CCC',
  }})
  const save=async()=>{
    await button(page,'填写理由并另存').click()
    await page.getByLabel('修订理由',{exact:true}).fill('按对照材料逐项核对后保留范围。')
    await button(page,'保存版本').click()
  }
  await save()
  await expect(page.getByRole('alert')).toContainText('重新核对范围')
  await expect(button(page,'填写理由并另存')).toBeDisabled()
  expect((await project()).project.head_id).toBe(base)
  await button(page,'重新核对范围').click()
  await expect(button(page,'填写理由并另存')).toBeEnabled()
  await layout(page,info,'direct-preview')
  await save()
  await expect(page.getByRole('heading',{name:'已保存的对照结果'})).toBeVisible()
  const state=await project()
  expect(state.versions.map(v=>v.stage).sort()).toEqual([1,3])
  expect(state.versions.find(v=>v.stage===3).parent_id).toBe(base)
  await step(page,'修订稿正文与导出').click()
  const download=await downloadWord(page,page.getByRole('link',{name:'导出修订稿 Word'}))
  await download.saveAs(info.outputPath('direct.docx'))
  expect(problems).toEqual([])
})

test('已有案例可手动撰写分层稿，刷新恢复所选依据且原稿不变',async({page},info)=>{
  const {base,project,problems}=await baseDraft(page,info,'case')
  await button(page,'分层撰写').click()
  const reference=page.locator('.evidence-item').filter({hasText:'alkoxy'}).first()
  await reference.getByRole('checkbox').check()
  await button(page,'前往分层撰写').click()
  await expect(button(page,'手动撰写分层稿')).toBeEnabled()
  await page.reload()
  await expect(step(page,'分层与上位概括')).toHaveAttribute('aria-current','step')
  await expect(button(page,'手动撰写分层稿')).toBeEnabled()
  await expect(button(page,'生成上位实施方案')).toHaveCount(0)
  await expect(page.getByText(/分层模型当前不可用|当前未提供可用的分层模型/)).toHaveCount(0)
  await expect(page.locator('.st-variable')).toHaveCount(1)
  await page.locator('.st-variable summary').click()
  await expect(page.locator('.st-fragments')).toContainText('来源 A')
  await layout(page,info,'drafting')
  await button(page,'手动撰写分层稿').click()
  const form=dialog(page,'手动撰写分层稿')
  await button(form,'取消').click()
  expect((await project()).project.head_id).toBe(base)
  await button(page,'手动撰写分层稿').click()
  await form.getByLabel('修改理由与本案支持').fill('沿用已核对的范围并标明参考条款。')
  await form.getByLabel('草稿标题').fill('人工核对的分层稿')
  await button(form,'另存新版本并核验').click()
  await expect(page.getByRole('heading',{name:'人工核对的分层稿'})).toBeVisible()
  await expect(page.locator('.layer-draft-paper')).toBeVisible()
  const state=await project()
  expect(state.versions.map(v=>v.stage).sort()).toEqual([1,2])
  expect(state.versions.find(v=>v.stage===2).parent_id).toBe(base)
  await step(page,'分层稿正文与导出').click()
  await page.reload()
  await expect(step(page,'分层稿正文与导出')).toHaveAttribute('aria-current','step')
  await expect(page.getByRole('link',{name:'导出分层稿 Word'})).toHaveAttribute('href',new RegExp(state.project.head_id+'/word'))
  expect(problems).toEqual([])
})

test('模拟分层模型可用，切换要求和取消授权均不发送，确认时只提交指定内容',async({page},info)=>{
  const {root,base,project,problems}=await baseDraft(page,info,'case')
  const sends=[]
  await page.route('**/api/me',async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),local_only:false}})
  })
  await page.route('**'+root,async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),layering_auto:true,layering_provider:'workbuddy_sdk',
      layering_models:[{id:'offline-mock',name:'模拟配置'}]}})
  })
  await page.route('**'+root+'/layering/**',async route=>{
    if(route.request().method()!=='POST')return route.continue()
    sends.push({path:new URL(route.request().url()).pathname,body:route.request().postDataJSON()})
    await route.fulfill({status:409,json:{detail:'本机模拟拦截'}})
  })
  await page.reload()
  await button(page,'分层撰写').click()
  await page.locator('.evidence-item').first().getByRole('checkbox').check()
  await button(page,'前往分层撰写').click()
  await button(page,'生成上位实施方案').click()
  await button(dialog(page,'确认分层分析范围'),'取消').click()
  await page.getByLabel('AI 撰写内容').selectOption('claims')
  await page.getByText('模型设置',{exact:true}).click()
  await page.getByRole('combobox',{name:'分层模型'}).selectOption('offline-mock')
  await page.getByLabel('分层撰写要求（选填）').fill('保留已确认的独立项范围')
  await button(page,'选择条款').click()
  await button(page,'前往分层撰写').click()
  await expect(page.getByLabel('分层撰写要求（选填）')).toHaveValue('保留已确认的独立项范围')
  await button(page,'生成权利要求分层建议').click()
  expect(sends).toEqual([])
  await button(page,'确认授权并生成').click()
  await expect(page.getByRole('alert')).toContainText('本机模拟拦截')
  expect(sends).toHaveLength(1)
  expect(sends[0].path).toBe(root+'/layering/auto')
  expect(sends[0].body).toMatchObject({task:'layering',revision_id:base,model:'offline-mock',question:'保留已确认的独立项范围'})
  expect(sends[0].body.evidence_ids).toHaveLength(1)
  await page.getByLabel('AI 撰写内容').selectOption('upper')
  await button(page,'生成上位实施方案').click()
  await expect(dialog(page,'确认分层分析范围')).toContainText('手选条款不限制自动检索范围')
  expect(sends).toHaveLength(1)
  await button(page,'确认授权并生成').click()
  await expect(page.getByRole('alert')).toContainText('本机模拟拦截')
  expect(sends).toHaveLength(2)
  expect(sends[1]).toEqual({path:root+'/layering/upper',body:{revision_id:base,model:'offline-mock'}})
  expect((await project()).project.head_id).toBe(base)
  expect(problems).toEqual([])
})

test('多份对照材料筛选不隐藏待核查总数，原件页码与结构可查',async({page},info)=>{
  await baseDraft(page,info,'prior')
  await button(page,'现有技术对照').click()
  await page.getByRole('checkbox',{name:/纳入对照/}).check()
  await page.route('**/prior-art/preview',async route=>{
    const response=await route.fetch()
    const result=await response.json()
    const evidence={label:'合成例 3',smiles:'CCO',page:3,evidence_id:'e3'}
    result.before=Array.from({length:9},(_,i)=>({...result.before[0],document_id:'synthetic-'+i,
      title:'合成对比文件 '+(i+1),matches:i===0?[evidence]:[],review_reasons:[],
      stereo_review:i===1?[{...evidence,evidence_id:'e4',smiles:'CC(F)Cl'}]:[]}))
    result.after=[]
    await route.fulfill({response,json:result})
  })
  await button(page,'开始对照').click()
  const items=page.locator('.prior-result')
  await expect(items).toHaveCount(9)
  await expect(page.getByText('1 条构型需核对')).toBeVisible()
  await page.getByLabel('仅看明确命中').check()
  await expect(items).toHaveCount(1)
  await expect(page.locator('.prior-filters')).toContainText('1 项需人工核查')
  await expect(items.locator('.prior-hit a')).toHaveAttribute('href',/#page=3$/)
  await expect(items.locator('.prior-structure code')).toBeHidden()
  await expect(items.locator('.prior-structure img')).toBeVisible()
  await page.screenshot({path:info.outputPath('prior-filter.png')})
  await items.locator('.prior-structure summary').click()
  await expect(items.locator('.prior-structure code')).toHaveText('CCO')
  await button(page,'清除筛选').click()
  await expect(items).toHaveCount(9)
})


test('上位稿下载分别携带预览和意见列表的版本，过期时提示刷新',async({page},info)=>{
  const {root,base,problems}=await baseDraft(page,info,'case')
  const id='synthetic'
  const path=root+'/layering/upper/'+id
  const calls=[]
  await page.route('**'+root,async route=>{
    const response=await route.fetch()
    const opinion={id,status:'open',task:'upper_layering',revision_id:base,opinion_token:'list-version',
      source:'program',body:{severity:'info',text:'本地合成上位意见',evidence_ids:[]}}
    await route.fulfill({response,json:{...await response.json(),opinions:[opinion]}})
  })
  await page.route('**'+path,route=>route.fulfill({json:{
    draft:{structures:{醚:{label:'式（I-1）',site_labels:{1:'Ra'}}}},references:[],revision_id:base,
    upper:{opinion_token:'preview-version',definitions:[
      {id:'one',group:'醚',site:1,case_ids:[],reason:'合成',options:[]},
    ]},
  }}))
  await page.route('**'+path+'/word**',route=>{
    calls.push(new URL(route.request().url()).searchParams.getAll('opinion_token'))
    return route.fulfill({status:409,json:{detail:'上位意见已更新，请刷新预览后重新下载。'}})
  })
  await page.reload()
  await button(page,'分层撰写').click()
  await page.locator('.evidence-item').first().getByRole('checkbox').check()
  await button(page,'前往分层撰写').click()
  await page.getByText('骨架拆分与原件核对',{exact:true}).click()
  await expect(page.locator('.layer-claim summary')).toContainText('式（I-1） Ra')
  const download=async()=>{
    await page.getByRole('link',{name:'导出 Word',exact:true}).click()
    await expect(page.getByRole('alert')).toContainText('刷新预览')
  }
  await download()
  await button(page,'版本记录').click()
  await button(page,'审核意见').click()
  await download()
  expect(calls).toEqual([['preview-version'],['list-version']])
  expect(problems).toEqual([])
})

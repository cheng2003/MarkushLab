import {test,expect} from '@playwright/test'
import {readFile} from 'node:fs/promises'

test.skip(process.env.MARKUSH_WORKSPACE_V2!=='1' || process.env.MARKUSH_LOCAL_ONLY!=='1',
  'Run against the isolated V2 browser server.')
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const step=(page,name)=>page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:new RegExp(name)})
test.use({viewport:{width:1366,height:768}})

async function start(page,info,{autoCreate=false}={}) {
  const issues=[]
  page.on('pageerror',e=>issues.push(e.message))
  page.on('request',request=>{
    if (/^https?:/.test(request.url()) && new URL(request.url()).hostname!=='127.0.0.1') issues.push('Non-local request')
  })
  await page.goto('/')
  await page.getByLabel('账号',{exact:true}).fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await expect(button(page,'新建项目')).toBeEnabled()
  if(!autoCreate||!await page.getByText('导入后自动新建项目。',{exact:false}).isVisible()) {
    await button(page,'新建项目').click()
    await page.getByPlaceholder('输入项目名称').fill(info.title)
    await button(page,'创建项目').click()
    await expect(page.getByText('导入后保存在当前项目。',{exact:false})).toBeVisible()
  }
  await page.screenshot({path:info.outputPath('import.png')})
  const upload=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  await button(page,'载入 8 条合成示例').click()
  const response=await upload
  expect((await response.json()).job_id).toBeNull()
  const root=new URL(response.url()).pathname.split('/imports')[0]
  await expect(button(page,'我已有通式')).toHaveAttribute('aria-pressed','true')
  expect((await (await page.request.get(root)).json()).jobs).toEqual([])
  await page.locator('.v2-zoom img').evaluate(img=>img.decode())
  await page.screenshot({path:info.outputPath('design.png')})
  return {issues,head:async()=>(await (await page.request.get(root)).json()).project.head_id}
}

test('已有通式直接匹配、核对、导出并恢复个人位置', async({page},info)=>{
  const {issues,head}=await start(page,info,{autoCreate:true})
  await page.reload()
  await button(page,'载入示例通式进行匹配').click()
  await expect(page.getByLabel('整批通式 SMILES')).toHaveValue('[*:1]Oc1ccc(F)cc1')
  await button(page,'预览批量拆分结果').click()
  const save=button(page,'确认保存拆分结果')
  const check=button(page,'保存前检查改动')
  await expect(save.or(check).first()).toBeVisible()
  expect(await head()).toBeNull()
  if (await save.isVisible()) await save.click()
  else {
    await check.click()
    await button(page,'确认保存新版本').click()
  }
  await expect(page.getByRole('heading',{name:'取代基与来源'})).toBeVisible()
  await expect(page.locator('.v2-stats')).toContainText('8 / 8')
  await expect(page.locator('.trace-chip').first()).toBeVisible()
  await page.locator('.trace-chip').first().click()
  await expect(page.locator('.v2-zoom img')).toHaveAttribute('src',/highlight/)
  const saved=await head()
  expect(saved).toBeTruthy()
  await page.screenshot({path:info.outputPath('check.png')})
  await step(page,'分层与范围').click()
  await expect(page.locator('details.scope-details').first()).toBeVisible()
  await step(page,'正文与导出').click()
  const download=page.waitForEvent('download')
  await page.getByRole('link',{name:'导出待核对稿 Word'}).click()
  const doc=await download
  expect(doc.suggestedFilename()).toMatch(/\.docx$/)
  expect((await readFile(await doc.path())).subarray(0,2).toString()).toEqual('PK')
  await page.reload()
  await expect(step(page,'正文与导出')).toHaveAttribute('aria-current','step')
  await page.getByRole('link',{name:'经典工作台',exact:true}).click()
  await expect(page.getByRole('link',{name:'返回新版工作台'})).toBeVisible()
  expect(await head()).toBe(saved)
  expect(issues).toEqual([])
})

test('代表分子精确查找与真实画布',async({page},info)=>{
  const {issues,head}=await start(page,info)
  await button(page,'从代表分子开始').click()
  const search=page.getByLabel('精确搜索编号')
  await search.fill('1')
  await expect(page.locator('.v2-sample')).toHaveCount(0)
  await search.fill('008')
  await button(page,'查看分子 008').click()
  await expect(page.locator('.v2-structure h3')).toContainText('008')
  await button(page,'从该分子选母核').click()
  const editor=page.getByRole('dialog',{name:'绘制整批通式'})
  await expect(editor.getByTestId('canvas')).toBeVisible({timeout:35000})
  await expect(editor.getByTestId('atom').first()).toBeAttached()
  await page.screenshot({path:info.outputPath('editor.png')})
  expect(await head()).toBeNull()
  await page.reload()
  await expect(button(page,'从代表分子开始')).toHaveAttribute('aria-pressed','true')
  await expect(page.locator('.v2-structure h3')).toContainText('008')
  expect(issues).toEqual([])
})

test('全自动预览只在明确采用后写稿',async({page},info)=>{
  const {issues,head}=await start(page,info)
  await button(page,'全自动生成').click()
  await button(page,'计算候选通式').click()
  await expect(button(page,'采用整套分组')).toBeVisible({timeout:60000})
  await page.screenshot({path:info.outputPath('auto.png')})
  expect(await head()).toBeNull()
  await button(page,'我已有通式').click()
  await button(page,'全自动生成').click()
  await button(page,'采用整套分组').click()
  expect(await head()).toBeNull()
  await button(page,'创建首稿并核算').click()
  await expect(page.locator('.v2-stats')).toContainText('8 / 8',{timeout:35000})
  expect(await head()).toBeTruthy()
  for (const width of [1366,1440,1920,390]) {
    await page.setViewportSize({width,height:width===1366?768:940})
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  }
  expect(issues).toEqual([])
})

test('分层或对照稿交回经典工作台，不请求基础通式核对数据',async({page},info)=>{
  const {issues,head}=await start(page,info)
  // Simulate a newer stage being saved in another tab. Do not mutate the actual draft.
  let stage=2
  let batchId
  let projectId
  await page.route('**/workspace',async route=>{
    const response=await route.fetch()
    const state=await response.json()
    projectId=state.project.id
    batchId=state.batch.id
    state.project.head_id='later-stage'
    state.cursor.step='check'
    await route.fulfill({response,json:state})
  })
  await page.route('**/revisions/later-stage',route=>route.fulfill({json:{
    revision:{id:'later-stage',stage,project_id:projectId,batch_id:batchId,data:{groups:[]}},
    job:{status:'done',result:{}}
  }}))
  page.on('request',req=>{if(req.url().includes('/input-traces/')) issues.push('Unexpected stage 1 trace')})
  for(const title of ['分层撰写','现有技术对照与修订']) {
    await page.reload()
    await expect(page.getByRole('link',{name:'在经典工作台继续'+title})).toHaveAttribute('href','/?classic=1')
    await expect(page.getByRole('heading',{name:'取代基与来源'})).toHaveCount(0)
    stage++
  }
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

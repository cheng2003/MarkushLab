import {test,expect} from '@playwright/test'
import {readFile} from 'node:fs/promises'

test.skip(process.env.MARKUSH_WORKSPACE_V2!=='1' || process.env.MARKUSH_LOCAL_ONLY!=='1',
  'Run against the isolated V2 browser server.')
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const step=(page,name)=>page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:new RegExp(name)})
test.use({viewport:{width:1366,height:768}})

async function start(page,info,{autoCreate=false,example='完整流程',count=8}={}) {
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
  await button(page,example).click()
  await page.locator('.v2-example-art img').evaluate(img=>img.decode())
  await page.screenshot({path:info.outputPath('import.png')})
  const upload=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  await button(page,'载入 '+count+' 条合成示例').click()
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
  await expect(page.locator('.wd-scope .wd-values')).toBeVisible()
  await page.locator('.wd-layout img').evaluateAll(images=>Promise.all(images.map(img=>img.decode())))
  await page.screenshot({path:info.outputPath('scope.png')})
  await step(page,'正文与导出').click()
  await expect(page.locator('.wd-paper')).toBeVisible()
  await page.locator('.wd-paper img').evaluateAll(images=>Promise.all(images.map(img=>img.decode())))
  await page.screenshot({path:info.outputPath('document.png')})
  await page.getByRole('button',{name:'编辑 · 完整通式定义'}).first().click()
  const field=page.getByLabel('人工正文',{exact:true})
  await field.fill('修改总述 · '+await field.inputValue())
  await button(page,'保存段落').click()
  await expect(page.locator('.wd-paper')).toContainText('修改总述')
  await page.locator('.wd-var').first().click()
  await expect(page.locator('.wd-side')).toContainText('完整取值')
  await page.locator('.wd-source button').first().click()
  await expect(page.getByLabel('核对变量')).toHaveValue('0/R1')
  await step(page,'正文与导出').click()
  await expect(page.locator('.wd-paper')).toContainText('修改总述')
  await button(page,'仅导出 R1').click()
  await expect(page.locator('.wd-paper')).not.toContainText('修改总述')
  await expect(page.locator('.wd-paper')).toContainText('具体取代基')
  await page.screenshot({path:info.outputPath('selected.png')})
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

test('双变量示例的示例通式与批次对应',async({page},info)=>{
  const {issues,head}=await start(page,info,{example:'双变量'})
  await page.reload()
  await button(page,'载入示例通式进行匹配').click()
  await expect(page.getByLabel('整批通式 SMILES')).toHaveValue('[*:1]Oc1ccc(N[*:2])cc1')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('环内变化 · 保留原位点，按建议补入 X 后重新匹配',async({page},info)=>{
  const {issues,head}=await start(page,info,{example:'环内变化'})
  await button(page,'载入示例通式进行匹配').click()
  await button(page,'预览批量拆分结果').click()
  await expect(page.locator('.drawing-totals')).toContainText('暂未匹配 3 条')
  const advice=page.getByLabel('补位预览建议')
  await expect(advice).toContainText('006、007、008')
  await expect(advice).toContainText('X1 可取 CH 或 N')
  await page.screenshot({path:info.outputPath('atom-advice.png')})
  await button(page,'补入 X1 重新预览').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 8 条')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

for(const [example,count] of [['环内变化',8],['变长链',146]]){
  test(example+' · 代表分子试算覆盖整批且原稿不变',async({page},info)=>{
    const {issues,head}=await start(page,info,{example,count})
    await button(page,'从代表分子开始').click()
    await button(page,'对齐比较与变量建议 · 6').click()
    await button(page,'试算整批变量建议').click()
    const option=page.locator('.rv-choice button').filter({hasText:count+'/'+count}).first()
    await expect(option).toBeVisible({timeout:30000})
    await option.click()
    await expect(page.locator('.rv-stats')).toContainText('唯一还原 '+count)
    const bring=button(page,'带入整批匹配')
    await expect(bring).toBeInViewport({ratio:0.95})
    await page.screenshot({path:info.outputPath('trial.png')})
    await bring.click()
    await expect(button(page,'另存为个人方案')).toBeVisible()
    expect(await head()).toBeNull()
    expect(issues).toEqual([])
  })
}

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

test('未试算的画布刷新后可以恢复，恢复不会建稿',async({page},info)=>{
  const {issues,head}=await start(page,info)
  await button(page,'绘制通式').click()
  const editor=page.getByRole('dialog',{name:'绘制整批通式'})
  await expect(editor.getByTestId('canvas')).toBeVisible({timeout:35000})
  await button(page,'通过 SMILES 载入结构').click()
  await page.getByLabel('结构 SMILES',{exact:true}).fill('[*:1]Oc1cc(F)ccc1')
  const record=page.waitForResponse(r=>r.url().endsWith('/workspace/canvases')&&r.request().method()==='PUT',{timeout:8500})
  await button(page,'载入画布').click()
  const response=await record
  expect(response.status(),await response.text()).toBe(200)
  await expect(editor).toContainText('已暂存到我的方案')
  await page.reload()
  await button(page,'我的方案').click()
  await page.screenshot({path:info.outputPath('saved-canvas.png')})
  await button(page,'恢复到画布').click()
  await expect(editor.getByTestId('canvas')).toBeVisible({timeout:35000})
  await expect(editor.getByTestId('atom').first()).toBeAttached()
  await button(page,'按此通式预览拆分').click()
  await expect(page.locator('.drawing-results')).toBeVisible()
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('多分子对齐、锁环、拒绝冲突与整批试算',async({page},info)=>{
  const {issues,head}=await start(page,info)
  await button(page,'从代表分子开始').click()
  await button(page,'对齐比较与变量建议 · 6').click()
  await expect(page.locator('.rv-tiles article')).toHaveCount(6)
  expect(await page.locator('.rv-tiles article').evaluateAll(cards=>cards.every((card,i)=>
    !i||cards.slice(0,i).every(other=>{
      const a=card.getBoundingClientRect(),b=other.getBoundingClientRect()
      return a.left>=b.right||a.top>=b.bottom||a.right<=b.left||a.bottom<=b.top
    })))).toBe(true)
  await button(page,'选中环 1').click()
  await button(page,'完全锁定选区').click()
  await expect(page.locator('.rv-pinned')).toContainText('完全锁定')
  await button(page,'全自动生成').click()
  await button(page,'从代表分子开始').click()
  await expect(page.locator('.rv-pinned')).toContainText('完全锁定')
  await button(page,'选中环 1').click()
  await button(page,'环变量').click()
  await expect(page.locator('.rv-review')).toContainText('锁定')
  await button(page,'取消试算').click()
  await button(page,'试算整批变量建议').click()
  await expect(page.locator('.rv-review')).toContainText('整批试算 · 8 条输入')
  await page.screenshot({path:info.outputPath('compare.png')})
  await button(page,'带入整批匹配').click()
  await expect(page.getByText(/确认保存时，将为本次采用的分子锁定/)).toBeVisible()
  await button(page,'另存为个人方案').click()
  await page.getByLabel('方案名称',{exact:true}).fill('保留环')
  await button(page,'保存方案').click()
  await expect(page.getByText('已存入我的方案')).toBeVisible()
  await page.reload()
  await button(page,'我的方案').click()
  await expect(page.locator('.id-cards')).toContainText('锁定 1 处')
  await button(page,'载入并重新匹配').click()
  await expect(page.getByText(/确认保存时，将为本次采用的分子锁定/)).toBeVisible()
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('全自动预览只在明确采用后写稿',async({page},info)=>{
  const {issues,head}=await start(page,info)
  await button(page,'全自动生成').click()
  await button(page,'计算候选通式').click()
  await expect(button(page,'采用整套分组')).toBeVisible({timeout:60000})
  await page.screenshot({path:info.outputPath('auto.png')})
  const cards=page.locator('.ds-option')
  expect(await cards.count()).toBeGreaterThan(1)
  await cards.filter({hasText:'保留主系列'}).first().click()
  await expect(page.locator('.ds-issues')).toBeVisible()
  await page.screenshot({path:info.outputPath('alternative.png')})
  await button(page,'转到代表分子').click()
  await expect(page.locator('.rv-tiles article').first()).toBeVisible()
  await button(page,'全自动生成').click()
  await expect(page.locator('.ds-issues')).toBeVisible()
  await cards.first().click()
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

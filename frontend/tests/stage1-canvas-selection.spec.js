import {openDraftAction,openProject,importDraft,openAdvanced,openScaffold,expandSystemPaper} from './fixtures/project.js'
import { expect, test } from '@playwright/test'

test.use({viewport:{width:1366,height:768}})
const button = (root,name)=>root.getByRole('button',{name,exact:true})
const atom = (canvas,label)=>canvas.locator('[data-testid="atom"][data-atomLabel="'+label+'"]')

async function workspace(page,title,rows,options={}) {
  const project=await openProject(page,title)
  const representative=!options.current&&!options.original
  const root='/api/projects/'+project
  const csv=['编号,SMILES',...rows.map((smiles,i)=>(i<26?String.fromCharCode(65+i):'M'+(i+1))+','+smiles)].join('\n')
  const file = {name:'series.csv',mimeType:'text/csv',buffer:Buffer.from(csv)}
  if (options.noDraft) {
    const upload = await page.request.post(root+'/imports?start=validate_only',{
      headers:{'X-Markush-Request':'1'},multipart:{file},
    })
    expect(upload.ok()).toBeTruthy()
    await page.reload()
    if (representative) await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
    else await openScaffold(page)
  } else {
    await importDraft(page,file)
    await openAdvanced(page)
    await expect(page.getByRole('heading',{name:'基础通式方案'})).toBeVisible()
    if (representative) await button(page,'返回工作步骤').click()
  }
  const head = async()=> (await (await page.request.get(root)).json()).project.head_id
  const before = await head()
  const modal=page.getByRole('dialog',{name:representative?'匹配结果预览':'自定义通式并批量提取取代基',exact:true})
  const editor=page.getByRole('dialog',{name:'绘制整批通式'})
  const canvas=editor.getByTestId('canvas')
  const use=button(editor,'预览匹配结果')
  if (representative) {
    await button(page,'从代表分子开始').click()
    await button(page,'查看分子 A').click()
    await button(page,'在 A 上框选母核').click()
    await expect(editor.getByText('代表分子 A',{exact:true})).toBeVisible()
  } else {
    await button(page,'自定义通式并批量提取取代基').click()
    await expect(modal.getByLabel('整批通式 SMILES')).toBeVisible()
    await expect(modal.getByText('从已有分子中选取母核',{exact:true})).toHaveCount(0)
    await expect(modal.getByLabel('选择代表分子',{exact:true})).toHaveCount(0)
    await expect(modal.getByRole('button',{name:'从该分子选母核',exact:true,includeHidden:true})).toHaveCount(0)
    if (options.original) await modal.getByLabel('整批通式 SMILES').fill(options.original)
    if (options.x) {
      await modal.getByText('原子变量 X（选填）').click()
      await modal.getByLabel('X 位取值').fill(options.x)
    }
    await button(modal,'绘制通式').click()
  }
  await expect(use).toBeEnabled({timeout:30000})
  if (options.replacement) {
    await expect(canvas.getByText('R9',{exact:true})).toHaveCount(1)
    await button(editor,'通过 SMILES 载入结构').click()
    await editor.getByLabel('结构 SMILES').fill(options.replacement)
    await button(editor,'载入画布').click()
    await expect(canvas.getByText('R9',{exact:true})).toHaveCount(0)
    await expect(use).toBeEnabled()
    await button(editor,'变量设置').click()
  }
  if(representative||options.original) {
    // The editor can enable Save before its first fit-to-view finishes.
    // SVG atoms are selected by coordinates, so wait for their layout to settle.
    await expect(canvas.getByTestId('atom').first()).toBeVisible()
    let previous
    await expect.poll(async()=>{
      const current=JSON.stringify(await positions(canvas.getByTestId('atom')))
      const stable=current!=='[]'&&current===previous
      previous=current
      return stable
    }).toBe(true)
  }
  return {modal,editor,canvas,use,head,before,root}
}

const examples=['Fc1ccc(OCC)cc1','Clc1ccc(OCC)cc1','Brc1ccc(OCC)cc1','CCO']
const molPreview='**/api/structure/selection'

test('锁定代表分子的选区，重开和换账号仍可查看，显式另存解除',async({page,browser},info)=>{
  const ctx=await workspace(page,'骨架锁 · 代表分子',examples.slice(0,3),{noDraft:true})
  const {canvas,editor,modal:preview,head,before,root}=ctx
  const points=await positions(canvas.getByTestId('atom'))
  await box(page,points.filter(p=>p.label!=='F'))
  await button(editor,'固定选中骨架').click()
  const pin=editor.getByRole('img',{name:'待固定的骨架 1'})
  await expect.poll(()=>pin.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  await page.screenshot({path:info.outputPath('structure-lock.png')})
  await button(editor,'将选中结构设为母核').click()
  await button(editor,'使用此母核').click()
  const {result,body}=await trial(page,ctx)
  expect(result.pins[0].core).toBe(body.core)
  expect(result.pins[0].core).not.toBe(body.pins[0].core)
  expect(result.pins[0].atoms).toHaveLength(9)
  expect(await head()).toBe(before)
  await button(preview,'批量提取取代基并建稿').click()
  await expect(preview).toHaveCount(0)
  const locked=await head()
  expect(locked).toBeTruthy()
  const current=async id=>await (await page.request.get(root+'/revisions/'+id)).json()
  expect((await current(locked)).structure_locks[0].ids).toEqual(['A','B','C'])
  const other=await browser.newPage({viewport:{width:1366,height:768}})
  try {
    await other.goto(page.url())
    await other.getByLabel('账号',{exact:true}).fill('browser-admin')
    await other.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
    await button(other,'登录').click()
    await button(other,'切换项目').click()
    await other.getByRole('dialog',{name:'切换项目'}).getByText('骨架锁 · 代表分子',{exact:true}).click()
    await other.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
    await button(other,'管理骨架锁（1）').click()
    await other.getByText('已锁定 1 处骨架',{exact:true}).click()
    const img=other.getByRole('img',{name:'骨架锁 1'})
    await expect.poll(()=>img.evaluate(node=>node.naturalWidth)).toBeGreaterThan(0)
    await other.screenshot({path:info.outputPath('other-account.png')})
  } finally {
    await other.close()
  }
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  await openAdvanced(page)
  await button(page,'自定义通式并批量提取取代基').click()
  const modal=page.getByRole('dialog',{name:'自定义通式并批量提取取代基',exact:true})
  await modal.getByText('已锁定 1 处骨架',{exact:true}).click()
  await expect(modal.getByRole('img',{name:'骨架锁 1'})).toBeVisible()
  await page.screenshot({path:info.outputPath('reopen.png')})
  await button(modal,'解除骨架锁 1').click()
  const dialog=page.getByRole('dialog',{name:'解除骨架锁',exact:true})
  await button(dialog,'返回').click()
  expect(await head()).toBe(locked)
  await button(modal,'解除骨架锁 1').click()
  await button(dialog,'确认解除并另存').click()
  await expect(modal).toHaveCount(0)
  const unlocked=await head()
  expect(unlocked).not.toBe(locked)
  expect((await current(unlocked)).structure_locks).toEqual([])
  expect((await current(locked)).structure_locks).toHaveLength(1)
})

test('在现稿上只锁定骨架时保留所有已核对取值',async({page})=>{
  const {root,modal,canvas,editor,head,before}=await workspace(page,'骨架锁 · 不改图',examples.slice(0,3),{current:true})
  await button(editor,'关闭').click()
  await expect(modal.getByLabel('选择已有通式')).toHaveCount(0)
  await modal.getByRole('button',{name:/^载入 /}).click()
  await button(modal,'绘制通式').click()
  await expect(button(editor,'预览匹配结果')).toBeEnabled({timeout:30000})
  const points=await positions(canvas.getByTestId('atom'))
  await box(page,points)
  await button(editor,'固定选中骨架').click()
  await button(editor,'固定选中骨架并另存版本').click()
  // The drawing dialog is already hidden while the editor is on top.
  await expect(editor).toHaveCount(0)
  await expect(modal).toHaveCount(0)
  const locked=await head()
  const current=async id=>await (await page.request.get(root+'/revisions/'+id)).json()
  expect(locked).not.toBe(before)
  expect((await current(locked)).structure_locks).toHaveLength(1)
  expect((await current(locked)).revision.data.groups).toEqual((await current(before)).revision.data.groups)
})

test('直接在正文通式上框选锁定，不经整批重拆',async({page})=>{
  const {root,modal,editor:batchEditor,head,before}=await workspace(page,'骨架锁 · 直接从正文',examples.slice(0,3),{current:true})
  await button(batchEditor,'关闭').click()
  await button(modal,'关闭').click()
  const draft=page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expandSystemPaper(page)
  await button(draft,'编辑结构 式（I-1）').click()
  const editor=page.getByRole('dialog',{name:'编辑结构 · 式（I-1）',exact:true})
  await expect(button(editor,'保存并重新核算')).toBeEnabled({timeout:30000})
  if (!(await button(editor,'固定选中骨架').isVisible())) await button(editor,'变量设置').click()
  await expect(button(editor,'固定选中骨架')).toBeVisible()
  await box(page,await positions(editor.getByTestId('canvas').getByTestId('atom')))
  await button(editor,'固定选中骨架').click()
  await expect(button(editor,'固定选中骨架并另存版本')).toBeVisible()
  await button(editor,'保存并重新核算').click()
  await expect(editor).toContainText('请先点「固定选中骨架并另存版本」')
  expect(await head()).toBe(before)
  await button(editor,'固定选中骨架并另存版本').click()
  await expect(editor).toHaveCount(0)
  const locked=await head()
  expect(locked).not.toBe(before)
  expect((await(await page.request.get(root+'/revisions/'+locked)).json()).structure_locks).toHaveLength(1)
})

async function positions(elements) {
  return elements.evaluateAll(nodes=>nodes.map(node=>{
    const {x,y,width,height} = node.getBoundingClientRect()
    return {x:x+width/2,y:y+height/2,label:node.getAttribute('data-atomLabel')}
  }))
}

async function box(page,points) {
  const xs=points.map(p=>p.x), ys=points.map(p=>p.y)
  await page.mouse.move(Math.min(...xs)-16,Math.min(...ys)-16)
  await page.mouse.down()
  await page.mouse.move(Math.max(...xs)+16,Math.max(...ys)+16,{steps:12})
  await page.mouse.up()
}

async function nearBond(page,canvas,symbol) {
  const [target] = await positions(atom(canvas,symbol))
  const bonds = await positions(canvas.getByTestId('bond'))
  const distance = p=>Math.hypot(p.x-target.x,p.y-target.y)
  const closest = bonds.sort((a,b)=>distance(a)-distance(b))[0]
  await page.mouse.click(closest.x,closest.y)
}

async function trial(page,{root,use,modal}) {
  const done = page.waitForResponse(r=>r.url().endsWith('/drawing')&&r.request().method()==='POST')
  await use.click()
  const response=await done
  expect(response.ok(),await response.text()).toBeTruthy()
  await expect(modal.locator('.drawing-results')).toBeVisible()
  const job=(await response.json()).job_id
  const result=(await (await page.request.get(root+'/jobs/'+job)).json()).result
  return {body:response.request().postDataJSON(),result}
}

test('从代表分子框选保留母核，先预览再预览，保存前检查前不动已保存版本',async({page},info)=>{
  const ctx=await workspace(page,'画布框选保留母核',examples)
  const {canvas,editor,modal,use,head,before}=ctx
  if (process.env.MARKUSH_LOCAL_ONLY==='1') await expect(button(editor,'从图片识别通式')).toHaveCount(0)
  await page.screenshot({path:info.outputPath('canvas.png')})
  const points=await positions(canvas.getByTestId('atom'))
  await box(page,points.filter(p=>p.label!=='F'))
  const request=page.waitForResponse(molPreview,{timeout:5000})
  await button(editor,'将选中结构设为母核').click()
  const response=await request
  expect(response.ok(),await response.text()).toBeTruthy()
  expect(response.request().postDataJSON().atoms).toHaveLength(9)
  expect(response.request().postDataJSON().reference).toBeTruthy()
  await expect(use).toBeDisabled()
  await expect(atom(canvas,'F')).toHaveCount(1)
  await page.screenshot({path:info.outputPath('preview.png')})
  await button(editor,'使用此母核').click()
  await expect(button(editor,'还原上次选区操作')).toBeVisible()
  await expect(atom(canvas,'F')).toHaveCount(0)
  await page.screenshot({path:info.outputPath('applied.png')})
  const {result,body}=await trial(page,ctx)
  expect(body.core).toContain('[*:1]')
  expect(result.auto_ids.slice().sort()).toEqual(['A','B','C'])
  expect(result.pending.map(row=>row.id)).toEqual(['D'])
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeEnabled()
  expect(await head()).toBe(before)
})

test('代表分子重新载入后仍核对原图，换成不同结构时不再沿用原图',async({page})=>{
  const {editor,canvas,head,before,root}=await workspace(page,'代表分子原图核对',examples,{noDraft:true})
  const original=(await (await page.request.get(root)).json()).batch.records.find(r=>r.id==='A').key
  expect(original).toBeTruthy()
  for(const [smiles,label,reference] of [[examples[1],'Cl',undefined],[original,'F',original]]){
    await button(editor,'通过 SMILES 载入结构').click()
    await editor.getByLabel('结构 SMILES').fill(smiles)
    await button(editor,'载入画布').click()
    await expect(atom(canvas,label)).toHaveCount(1)
    await button(editor,'变量设置').click()
    await nearBond(page,canvas,label)
    const selected=page.waitForResponse(molPreview)
    await button(editor,'从选中的化学键断开').click()
    const response=await selected
    expect(response.ok(),await response.text()).toBeTruthy()
    expect(response.request().postDataJSON().reference).toBe(reference)
    await button(editor,'取消预览').click()
  }
  expect(await head()).toBe(before)
})

test('选键分两侧，取消和还原保留画图前的内容',async({page},info)=>{
  const original='c1ccc([*:9])cc1'
  const {editor,canvas,modal,use,head,before}=await workspace(page,'画布切分选择保留侧',examples,{original,replacement:examples[1]})
  await nearBond(page,canvas,'Cl')
  await button(editor,'从选中的化学键断开').click()
  const larger=button(editor,'保留此侧（9 个原子）')
  await expect(larger).toBeVisible({timeout:5000})
  await expect(button(editor,'保留此侧（1 个原子）')).toBeVisible()
  await page.screenshot({path:info.outputPath('cut.png')})
  await button(editor,'取消预览').click()
  await expect(use).toBeEnabled()
  await expect(atom(canvas,'Cl')).toHaveCount(1)
  await button(editor,'从选中的化学键断开').click()
  await larger.click()
  await expect(atom(canvas,'Cl')).toHaveCount(0)
  const undo=button(editor,'还原上次选区操作')
  await expect(undo).toBeVisible()
  // The atom is visible before the verification response releases the canvas.
  let release
  const held=new Promise(resolve=>{release=resolve})
  const check='**/api/structure/molfile-to-smiles'
  await page.route(check,async route=>{await held;await route.continue()},{times:1})
  const verifying=page.waitForRequest(check,{timeout:10000})
  try {
    await undo.click()
    await verifying
    await expect(atom(canvas,'Cl')).toHaveCount(1)
    await expect(button(editor,'关闭')).toBeDisabled({timeout:2500})
  } finally {release()}
  await expect(editor.getByText('已还原上次选区操作',{exact:true})).toBeVisible()
  await expect(button(editor,'关闭')).toBeEnabled()
  await button(editor,'关闭').click()
  await expect(modal.getByLabel('整批通式 SMILES')).toHaveValue(original)
  expect(await head()).toBe(before)
})

test('点原子设置 X 位，拒绝遗漏基准元素并按选择执行整批预览',async({page})=>{
  const ctx=await workspace(page,'原子设为X',['CCOc1ccc(F)cc1','CCSc1ccc(F)cc1'])
  const {editor,canvas}=ctx
  await atom(canvas,'O').click({force:true})
  const allowed=editor.getByLabel('新增 X 位取值')
  await expect(allowed).toHaveValue('O/S')
  expect((await allowed.locator('option').allTextContents()).every(value=>value.split('/').includes('O'))).toBe(true)
  await editor.getByLabel('新增 X 位取值').selectOption('O/S')
  await button(editor,'设为 X1').click()
  await expect(canvas.getByText('X1',{exact:true})).toHaveCount(1)
  await button(editor,'移除 X1 及其取值').click()
  await expect(canvas.getByText('X1',{exact:true})).toHaveCount(0)
  await atom(canvas,'O').click({force:true})
  await button(editor,'设为 X1').click()
  await expect(canvas.getByText('X1',{exact:true})).toHaveCount(1)
  const {body,result}=await trial(page,ctx)
  expect(body.atom_choices).toEqual({X1:['O','S']})
  expect(body.core).toContain('[O:1]')
  expect(result.auto_ids.slice().sort()).toEqual(['A','B'])
})

test('框选连接链、碳数与整环，确认后保留标签和真实连接',async({page})=>{
  const ctx=await workspace(page,'设为片段变量',['CCOc1ccc(F)cc1','CCCOc1ccc(F)cc1'])
  const {editor,canvas}=ctx
  const points=await positions(canvas.getByTestId('atom'))
  const oxygen=points.find(p=>p.label==='O')
  const fluorine=points.find(p=>p.label==='F')
  const chain=points.filter(p=>(p.x-oxygen.x)*(oxygen.x-fluorine.x)>0)
  const ring=points.filter(p=>p.label==='C' && !chain.includes(p))
  expect(chain.length).toBe(2)
  expect(ring.length).toBe(6)
  await box(page,ring)
  if(!await button(editor,'环A').isVisible()) await editor.getByText('常用标签',{exact:true}).click()
  await button(editor,'环A').click()
  await expect(button(editor,'设为 环A')).toBeVisible({timeout:5000})
  await button(editor,'设为 环A').click()
  await expect(canvas.getByText('环A',{exact:true})).toHaveCount(1)
  await button(editor,'还原上次选区操作').click()
  await expect(canvas.getByTestId('atom')).toHaveCount(10)
  await expect(ctx.use).toBeEnabled()
  const [start,end]=chain.sort((a,b)=>a.x-b.x)
  await page.mouse.move(end.x+24,end.y+24)
  await page.mouse.down()
  await page.mouse.move(start.x-8,start.y-16,{steps:12})
  await page.mouse.up()
  if(!await button(editor,'L').isVisible()) await editor.getByText('常用标签',{exact:true}).click()
  await button(editor,'L').click()
  await expect(button(editor,'设为 L')).toBeVisible({timeout:5000})
  await button(editor,'取消预览').click()
  await editor.getByText('碳链长度（如 C1-C6）').click()
  await button(editor,'C1-C6').click()
  await button(editor,'设为 C1-C6').click()
  await expect(canvas.getByText('C1-C6',{exact:true})).toHaveCount(1)
  const {body,result}=await trial(page,ctx)
  expect(body.core).toContain('C1-C6')
  expect(result.auto_ids.slice().sort()).toEqual(['A','B'])
})

test('手性输入分子选键后保留指定构型，按原流程核验',async({page})=>{
  const ctx=await workspace(page,'手性分子选键',['N[C@H](F)[C@@H](Br)[C@H](Cl)CO','N[C@H](F)[C@@H](I)[C@H](Cl)CO'])
  const {editor,canvas}=ctx
  await nearBond(page,canvas,'Br')
  await button(editor,'从选中的化学键断开').click()
  await button(editor,'保留此侧（8 个原子）').click()
  await expect(atom(canvas,'Br')).toHaveCount(0)
  const {body,result}=await trial(page,ctx)
  expect(body.core.match(/@@?/g)).toHaveLength(3)
  expect(result.auto_ids.slice().sort()).toEqual(['A','B'])
})

test('通式已有 R 与 X 位，选键后保持原位编号',async({page})=>{
  const original='CC[O:1]c1cc(F)ccc1[*:9]'
  const ctx=await workspace(page,'保留已有R与X',['CCOc1cc(F)ccc1N','CCSc1cc(Br)ccc1N'],{current:true,original,x:'X1=O/S'})
  const {editor,canvas}=ctx
  await nearBond(page,canvas,'F')
  await button(editor,'从选中的化学键断开').click()
  await button(editor,'使用此母核').click()
  await expect(canvas.getByText('X1',{exact:true})).toHaveCount(1)
  const {body,result}=await trial(page,ctx)
  expect(body.core).toContain('[*:9]')
  expect(body.core).toContain('[*:2]')
  expect(body.atom_choices).toEqual({X1:['O','S']})
  expect(result.auto_ids.slice().sort()).toEqual(['A','B'])
})

test('合成 146 条复杂系列选键预览，整批保存前检查可取消且逐条还原',async({page},info)=>{
  const base=part=>'N#Cc1cc2cc('+part+')ccc2nc1C(=O)NCCN3CCOCC3'
  const rows=[base('F')]
  for (let n=1;n<=5;n++) {
    for (let m=1;m<=6;m++) {
      for (const tail of ['O','F','Cl','N','C#N']) {
        rows.push(base('C(=O)N('+'C'.repeat(n)+')'+'C'.repeat(m)+tail))
      }
    }
  }
  const ctx=await workspace(page,'选键核验146条',rows.slice(0,146),{noDraft:true,original:rows[0]})
  const {editor,canvas,modal,head}=ctx
  await nearBond(page,canvas,'F')
  const selected=page.waitForResponse(molPreview)
  await button(editor,'从选中的化学键断开').click()
  const response=await selected
  expect(response.ok(),await response.text()).toBeTruthy()
  const {options}=await response.json()
  expect(options).toHaveLength(2)
  await button(editor,'保留此侧（'+options[0].atoms+' 个原子）').click()
  await expect(ctx.use).toBeEnabled()
  await page.screenshot({path:info.outputPath('complex.png')})
  const {result}=await trial(page,ctx)
  expect(result.auto_ids.length).toBe(146)
  expect(new Set(Object.values(result.auto).map(terms=>JSON.stringify(terms))).size).toBe(146)
  const pending=page.waitForResponse('**/drawing/preview')
  await modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/}).click()
  const preflight=await pending
  expect(preflight.ok()).toBeTruthy()
  expect((await preflight.json()).strict.drawing_summary).toMatchObject({applied:146,total:146,verified:146})
  const decision=page.getByRole('dialog',{name:'批量提取取代基',exact:true})
  await expect(decision).toBeVisible()
  await expect(button(decision,'确认保存新版本')).toBeEnabled()
  await page.screenshot({path:info.outputPath('preflight.png')})
  await button(decision,'返回修改').click()
  expect(await head()).toBeNull()
})

test('换选区后旧预览失效，载入复验失败时还原画布',async({page})=>{
  const ctx=await workspace(page,'验证选区安全',examples)
  const {editor,canvas,head,before}=ctx
  await atom(canvas,'O').click({force:true})
  await button(editor,'将选中结构设为母核').click()
  await expect(button(editor,'使用此母核')).toBeVisible()
  await atom(canvas,'F').click({force:true})
  await button(editor,'使用此母核').click()
  await expect(editor.getByRole('alert')).toContainText('选区已变动')
  await expect(canvas.getByTestId('atom')).toHaveCount(10)
  await nearBond(page,canvas,'F')
  await button(editor,'从选中的化学键断开').click()
  await page.route('**/api/structure/molfile-to-smiles',route=>route.fulfill({json:{smiles:'CC'}}),{times:1})
  await button(editor,'保留此侧（9 个原子）').click()
  await expect(editor.getByRole('alert')).toContainText('立体信息不一致')
  await expect(canvas.getByTestId('atom')).toHaveCount(10)
  await expect(atom(canvas,'F')).toHaveCount(1)
  await nearBond(page,canvas,'F')
  await button(editor,'从选中的化学键断开').click()
  await button(editor,'保留此侧（9 个原子）').click()
  await expect(button(editor,'还原上次选区操作')).toBeVisible()
  await expect(atom(canvas,'F')).toHaveCount(0)
  expect(await head()).toBe(before)
})

test('拒绝切断苯环和把氧当碳链，画布原样保留',async({page})=>{
  const {editor,canvas,use}=await workspace(page,'拒绝拆环',examples)
  const ringAtom=atom(canvas,'C').last()
  await ringAtom.click({force:true})
  await button(editor,'将选中结构设为母核').click()
  await expect(editor.getByRole('alert')).toContainText(/完整环系|单键/)
  await atom(canvas,'O').click({force:true})
  await editor.getByText('碳链长度（如 C1-C6）').click()
  await button(editor,'C1-C6').click()
  await expect(editor.getByRole('alert')).toContainText('单键碳链')
  await expect(atom(canvas,'O')).toHaveCount(1)
  await expect(canvas.getByTestId('atom')).toHaveCount(10)
  await expect(use).toBeEnabled()
})

test('显式合并两个 R 位，取消预览不改变量，确认后整批保存前检查可回退',async({page},info)=>{
  const original='NCc1ccc(C([*:1])[*:2])cc1'
  const ctx=await workspace(page,'合并变量保存前检查',[
    'NCc1ccc(C(F)Cl)cc1','NCc1ccc(C(F)Br)cc1','NCc1ccc(C(O)Cl)cc1',
  ],{current:true,original})
  const {editor,canvas,head,before,modal,use}=ctx
  const merge=button(editor,'合并选中 R 位')
  await merge.click()
  await expect(editor.getByRole('alert')).toContainText('至少两个编号 R 位')
  await page.screenshot({path:info.outputPath('source.png')})
  const points=await positions(canvas.getByTestId('atom'))
  const r = points.filter(p=>p.label==='R#')
  expect(r).toHaveLength(2)
  const dist = p=>r.reduce((sum,v)=>sum+Math.hypot(p.x-v.x,p.y-v.y),0)
  const carbon=points.filter(p=>p.label==='C').sort((a,b)=>dist(a)-dist(b))[0]
  await box(page,[...r,carbon])
  if(!await button(editor,'L').isVisible()) await editor.getByText('常用标签',{exact:true}).click()
  await button(editor,'L').click()
  await expect(editor.getByRole('alert')).toContainText('移除现有变量')
  await merge.click()
  const confirm=button(editor,'确认合并为 R3')
  await expect(confirm).toBeVisible()
  await expect(editor.getByRole('group',{name:'选区预览'})).toContainText('R1、R2')
  await expect(use).toBeDisabled()
  await expect(canvas.getByText('R1',{exact:true})).toHaveCount(1)
  await page.screenshot({path:info.outputPath('merge.png')})
  await button(editor,'取消预览').click()
  await expect(canvas.getByText('R2',{exact:true})).toHaveCount(1)
  await merge.click()
  await confirm.click()
  await expect(canvas.getByText('R3',{exact:true})).toHaveCount(1)
  await expect(canvas.getByText('R1',{exact:true})).toHaveCount(0)
  await expect(canvas.getByText('R2',{exact:true})).toHaveCount(0)
  const {body,result}=await trial(page,ctx)
  expect(body.core).toContain('[*:3]')
  expect(result.auto_ids.length).toBe(3)
  const pending=page.waitForResponse('**/drawing/preview')
  await modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/}).click()
  const response=await pending
  expect(response.ok()).toBeTruthy()
  expect((await response.json()).strict.drawing_summary).toMatchObject({applied:3,total:3,verified:3})
  await button(page,'返回修改').click()
  expect(await head()).toBe(before)
})

test('双端合并只替换选中的 R2、R3，保留 X1、R9',async({page},info)=>{
  const original='NC[O:1]CC([*:2])C([*:3])O[*:9]'
  const ctx=await workspace(page,'双端合并保留原编号',[
    'NCOCC(F)C(Cl)OC','NCSCC(Br)C(F)OC','NCSCC(O)C(Br)OC',
  ],{current:true,original,x:'X1=O/S',noDraft:true})
  const {editor,canvas,head,before,use}=ctx
  const points=await positions(canvas.getByTestId('atom'))
  const r=await positions(canvas.getByText(/^R[23]$/))
  expect(r.length).toBe(2)
  const carbons=r.map(p=>{
    const d=v=>Math.hypot(v.x-p.x,v.y-p.y)
    return points.filter(p=>p.label==='C').sort((a,b)=>d(a)-d(b))[0]
  })
  await box(page,[...r,...carbons])
  await page.screenshot({path:info.outputPath('source.png')})
  await button(editor,'合并选中 R 位').click()
  const confirm=button(editor,'确认合并为 R4')
  await expect(confirm).toBeVisible({timeout:4000})
  await expect(editor.getByRole('group',{name:'选区预览'})).toContainText('R2、R3')
  await confirm.click()
  await expect(use).toBeEnabled()
  await expect(canvas.getByText('R4',{exact:true})).toHaveCount(1)
  await expect(canvas.getByText('X1',{exact:true})).toHaveCount(1)
  await expect(canvas.getByText('R9',{exact:true})).toHaveCount(1)
  await page.screenshot({path:info.outputPath('merged.png')})
  const {body,result}=await trial(page,ctx)
  expect(body.core).toContain('[*:4]')
  expect(body.core).toContain('[*:9]')
  expect(body.atom_choices).toEqual({X1:['O','S']})
  expect(result.auto_ids.slice().sort()).toEqual(['A','B'])
  expect(result.families.some(f=>f.ids.includes('C')&&f.options.length===2)).toBeTruthy()
  expect(await head()).toBe(before)
})

test('换图载入期间关闭会取消转换，重新打开仍用原始通式',async({page})=>{
  const original='c1ccc([*:9])cc1'
  const {editor,modal,canvas,use,head,before}=await workspace(page,'关闭后重开画布',examples,{original,replacement:examples[0]})
  await button(editor,'通过 SMILES 载入结构').click()
  await editor.getByLabel('结构 SMILES').fill('CC')
  const target='**/api/structure/molfile?*'
  let release
  const gate=new Promise(resolve=>{release=resolve})
  await page.route(target,async route=>{
    await gate
    await route.fulfill({status:422,json:{detail:'旧画布加载失败'}}).catch(()=>{})
  },{times:1})
  const started=page.waitForRequest(target)
  let pending
  try {
    await button(editor,'载入画布').click()
    pending=await started
    await button(editor,'关闭').click()
    await expect(editor).toHaveCount(0)
    await expect(modal.getByLabel('整批通式 SMILES')).toHaveValue(original)
    await button(modal,'绘制通式').click()
    await expect(use).toBeEnabled({timeout:30000})
  } finally { release() }
  await expect.poll(()=>pending.failure()?.errorText).toContain('ABORTED')
  await expect(canvas.getByText('R9',{exact:true})).toHaveCount(1)
  await expect(editor.getByRole('alert')).toHaveCount(0)
  expect(await head()).toBe(before)
})

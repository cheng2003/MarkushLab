import {openProject,waitJob,openAdvanced,openSystemPaper,openScaffold,enableMockModelUI} from './fixtures/project.js'
import { expect, test } from '@playwright/test'

const headers = {'X-Markush-Request':'1'}
const button = (scope,name) => scope.getByRole('button',{name,exact:true})
const chain = 'N#Cc1cc(Cl)cc([*:17][*:26][*:32])c1'
const chainRows = ['A,N#Cc1cc(Cl)cc(CO)c1','B,N#Cc1cc(Cl)cc(CN)c1']

test('首绘本地算法比较按当前偏好核对原子，切换偏好不复用旧选择', async ({page})=>{
  const {head,modal,open,run} = await batch(page,'本机核对偏好',chainRows)
  await open(chain)
  await run()
  await modal.getByText('比较取代基提取方式',{exact:true}).click()
  const instruction = modal.getByLabel('希望如何拆分')
  const results = modal.getByRole('region',{name:'拆分方式比较结果'})
  const selection = results.locator('button[aria-pressed=true]')
  const local = async text=>{
    await instruction.fill(text)
    await expect(results).toHaveCount(0)
    const request = page.waitForRequest(r=>r.url().endsWith('/drawing/compare'))
    await button(modal,'本地算法比较').click()
    expect((await request).postDataJSON()).toMatchObject({instruction:text,use_model:false,include_structures:false})
    await expect(results).toBeVisible()
  }
  await local('R17为亚甲基，R26为单键直连')
  await expect(selection).toContainText('原子位置符合所填偏好')
  const first = await selection.locator('b').innerText()
  const comparison=page.waitForResponse(r=>r.url().endsWith('/drawing/compare')&&r.ok())
  await local('R17为单键直连，R26为亚甲基')
  await expect(selection).toContainText('原子位置符合所填偏好')
  expect(await selection.locator('b').innerText()).not.toBe(first)
  expect((await (await comparison).json()).timing.cache_hits).toBe(4)
  await expect(results).not.toContainText(/次本机核验|范围已核完/)
  await local('不要求中间为羰基')
  await expect(results).toContainText('未能完整核对')
  await expect(selection).toHaveCount(0)
  expect(await head()).toBeNull()
})

test('首绘本地算法比较仅预览，填入后保存前检查保存，调整后比较失效', async ({page})=>{
  const {head,modal,results,open,run,preview,apply} = await batch(page,'首绘比较流程',chainRows)
  await open(chain)
  const {result} = await run()
  const comparison = modal.getByRole('region',{name:'拆分方式比较结果'})
  const compare = button(modal,'本地算法比较')
  const requests = []
  await page.route('**/drawing/compare',async route=>{
    requests.push(route.request().postDataJSON())
    await route.continue()
  })
  await modal.getByText('比较取代基提取方式',{exact:true}).click()
  await compare.click()
  await expect(comparison).toBeVisible()
  await expect(comparison).toContainText('多种拆分方式的本机核对结果相同')
  await expect(comparison.locator('button[aria-pressed=true]')).toHaveCount(0)
  const fragments=results.getByRole('region',{name:'同一分子的分配结果对比'})
  await expect(fragments.getByRole('button')).toHaveCount(result.families[0].options.length)
  await fragments.getByLabel('对照编号').selectOption('B')
  await expect(fragments.getByRole('img',{name:'对比分子 B'})).toBeVisible()
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  expect(requests[0]).toMatchObject({use_model:false,include_structures:false})
  expect(await head()).toBeNull()
  const trial = comparison.getByRole('button',{name:/方案 2/})
  await trial.click()
  await expect(trial).toHaveAttribute('aria-pressed','true')
  await expect(button(fragments,'查看方案 2 的分配结果')).toHaveAttribute('aria-pressed','true')
  expect(await head()).toBeNull()
  await modal.getByRole('button',{name:/填入方案 2 的 .* 条选择/}).click()
  await expect(comparison).toHaveCount(0)
  const plan = await preview()
  expect(plan.request.selections.length).toBeGreaterThan(0)
  expect(plan.request.learned_ids?.sort()).toEqual(['A','B'])
  expect(plan.request.manual_ids).toBeUndefined()
  const saved = await apply(plan)
  expect(saved.job.result.verified_ids.sort()).toEqual(['A','B'])
  expect(saved.revision.data.groups[0].assignments).toEqual(result.families[0].options[1].assignments)
})

test('首绘排除与逐条选择均使旧比较失效', async ({page})=>{
  const {head,modal,results,open,run} = await batch(page,'首绘比较失效',chainRows)
  await open(chain)
  await run()
  const comparison = modal.getByRole('region',{name:'拆分方式比较结果'})
  await modal.getByText('比较取代基提取方式',{exact:true}).click()
  await button(modal,'本地算法比较').click()
  await expect(comparison).toBeVisible()
  await results.getByLabel('查看本类分子').selectOption('B')
  await button(results,'本通式不采用此分子 · B').click()
  await expect(comparison).toHaveCount(0)
  await button(results,'取消排除 · B').click()
  await modal.getByText('比较取代基提取方式',{exact:true}).click()
  await button(modal,'本地算法比较').click()
  await expect(comparison).toBeVisible()
  await results.getByLabel('查看本类分子').selectOption('B')
  await results.getByLabel('单独调整 B').selectOption({label:'拆分方式 1'})
  await expect(comparison).toHaveCount(0)
  expect(await head()).toBeNull()
})

async function batch(page,title,rows,auto=false) {
  if (test.info().repeatEachIndex) title += ' · 复验 '+test.info().repeatEachIndex
  const project = await openProject(page,title)
  const root = '/api/projects/'+project
  const uploaded = await page.request.post(root+'/imports?auto_draft='+auto,{headers,multipart:{file:{
    name:'batch-drawing.csv',mimeType:'text/csv',buffer:Buffer.from(['id,SMILES',...rows].join('\n')),
  }}})
  expect(uploaded.ok()).toBeTruthy()
  const {batch_id,job_id} = await uploaded.json()
  if(auto)await waitJob(page,root,job_id)
  const path = root+'/batches/'+batch_id+'/drawing'
  const head = async ()=>(await (await page.request.get(root)).json()).project.head_id
  const modal = page.getByRole('dialog',{name:'自定义通式并批量提取取代基'})
  const confirm = page.getByRole('dialog',{name:'批量提取取代基',exact:true})
  const results = modal.getByRole('region',{name:'匹配结果'})
  const input = modal.getByLabel('整批通式 SMILES')
  async function open(core) {
    await page.reload()
    if(await head()){
      await openSystemPaper(page)
      await openAdvanced(page)
    }else await openScaffold(page)
    await button(page,'自定义通式并批量提取取代基').click()
    await input.fill(core)
  }
  async function post(control,suffix) {
    const submitted = page.waitForResponse(r=>r.url().endsWith(path+suffix)&&r.request().method()==='POST')
    await control.click()
    const response = await submitted
    expect(response.ok()).toBeTruthy()
    // Job creation, local save preflight and commit must never use the cancellation channel.
    expect(response.request().headers()['x-markush-preview']).toBeUndefined()
    return {request:response.request().postDataJSON(),response:await response.json()}
  }
  async function run() {
    const {request,response} = await post(button(modal,'预览匹配结果'),'')
    await expect(results).toBeVisible({timeout:20000})
    const job = await (await page.request.get(root+'/jobs/'+response.job_id)).json()
    expect(job.status).toBe('done')
    return {request,result:job.result}
  }
  async function preview() {
    const before = await head()
    const plan = await post(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/}),'/preview')
    await expect(confirm).toBeVisible()
    expect(await head()).toBe(before)
    expect(plan.request.expected_head).toBe(before)
    return plan
  }
  async function apply(plan) {
    const {request,response} = await post(confirm.getByRole('button',{name:/^(确认保存新版本|按 \d+ 式保存)$/}),'/apply')
    expect(request).toMatchObject({
      preview_id:plan.response.preview_id, expected_head:plan.request.expected_head, confirmed:true,
    })
    await expect(modal).toHaveCount(0)
    expect(await head()).toBe(response.revision_id)
    let detail
    await expect.poll(async()=>{
      detail = await (await page.request.get(root+'/revisions/'+response.revision_id)).json()
      return detail.job?.status
    }).toBe('done')
    return detail
  }
  return {root,batch_id,head,modal,confirm,results,input,open,run,preview,apply}
}

test('图片识别等待中关闭编辑器，只中止本张图片并保留整批输入',async({page})=>{
  await enableMockModelUI(page)
  const {head,modal,open,input}=await batch(page,'关闭图片识别',chainRows)
  await open(chain)
  await button(modal,'绘制通式').click()
  const editor=page.getByRole('dialog',{name:'绘制整批通式'})
  await expect(button(editor,'预览匹配结果')).toBeEnabled({timeout:30000})
  await button(editor,'从图片识别通式').click()
  await editor.getByLabel('通式图片',{exact:true}).setInputFiles({
    name:'synthetic.png',mimeType:'image/png',
    buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aTYQAAAAASUVORK5CYII=', 'base64'),
  })
  const imagePath='**/api/structure/image-to-formula?*'
  let release
  const gate=new Promise(resolve=>{release=resolve})
  await page.route(imagePath,async route=>{
    await gate
    await route.fulfill({json:{smiles:'CC',variables:[],warnings:[]}}).catch(()=>{})
  })
  try {
    const started=page.waitForRequest(imagePath)
    await button(editor,'识别并载入画布').click()
    const request=await started
    expect(request.headers()['content-type']).toContain('multipart/form-data')
    const id=request.headers()['x-markush-preview']
    expect(id).toMatch(/^[a-f0-9]{32}$/)
    await expect(button(editor,'预览匹配结果')).toBeDisabled()
    const cancelled=page.waitForResponse('**/api/ai/previews/'+id+'/cancel')
    await button(editor,'关闭').click()
    await expect(editor).toHaveCount(0)
    expect((await cancelled).ok()).toBe(true)
  } finally { release() }
  await expect(input).toHaveValue(chain)
  expect(await head()).toBeNull()
})

test('未建稿可从画布预览批量拆分结果，取消保存前检查后能修改例外并重新确认', async ({page})=>{
  const {head,modal,confirm,results,open,run,preview,apply} = await batch(page,'画通式 · 自动匹配',[
    'A,N#Cc1ccc(F)cc1','B,N#Cc1ccc(Cl)cc1','C,N#Cc1ccc(Br)cc1','D,CCO',
  ])
  await open('N#Cc1ccc([*:12])cc1')
  await button(modal,'绘制通式').click()
  const editor = page.getByRole('dialog',{name:'绘制整批通式'})
  const use = button(editor,'预览匹配结果')
  await expect(use).toBeEnabled({timeout:30000})
  const started = page.waitForResponse(r=>r.url().endsWith('/drawing')&&r.request().method()==='POST')
  await use.click()
  await expect(editor).toHaveCount(0)
  const response = await started
  const request = response.request().postDataJSON()
  const {job_id} = await response.json()
  await expect(results).toBeVisible()
  const {result} = await (await page.request.get(response.url().split('/batches/')[0]+'/jobs/'+job_id)).json()
  expect(request.expected_head).toBeNull()
  expect(result.auto_ids.slice().sort()).toEqual(['A','B','C'])
  expect(result.pending.map(row=>row.id)).toEqual(['D'])
  await button(results,'按编号查看').click()
  await results.getByLabel('查看自动匹配结果').fill('B')
  await expect(results.getByRole('img',{name:'分子 B'})).toBeVisible()
  await button(results,'本通式不采用此分子 · B').click()
  const first = await preview()
  expect(first.request).toMatchObject({selections:[],excluded_ids:['B'],lock:false})
  await expect(confirm).toContainText('还原一致 0 → 2 / 4')
  await button(confirm,'返回修改').click()
  expect(await head()).toBeNull()
  await button(results,'取消排除 · B').click()
  const second = await preview()
  expect(second.request.excluded_ids).toEqual([])
  expect(second.response.preview_id).not.toBe(first.response.preview_id)
  const detail = await apply(second)
  expect(detail.job.result.verified_ids.slice().sort()).toEqual(['A','B','C'])
  expect(detail.job.result.unassigned_ids).toEqual(['D'])
})

test('短链只提示同批参照，排除参照后不勾选歧义分配结果', async ({page})=>{
  const {results,open,run,preview,apply} = await batch(page,'画通式 · 排除同批参照',[
    chainRows[0],'B,N#Cc1cc(Cl)cc(CNO)c1','C,N#Cc1cc(Cl)cc(CCC)c1',
  ])
  await open(chain)
  const {result} = await run()
  expect(result.auto_ids.sort()).toEqual(['B','C'])
  expect(result.families[0].ids).toEqual(['A'])
  const hint = results.getByText('同批参照 1 条，仍需确认')
  await expect(hint).toBeVisible()
  await button(results,'按编号查看').click()
  await results.getByLabel('查看自动匹配结果').fill('B')
  await button(results,'本通式不采用此分子 · B').click()
  await expect(hint).toHaveCount(0)
  const plan = await preview()
  expect(plan.request).toMatchObject({selections:[],excluded_ids:['B']})
  const saved = await apply(plan)
  expect(saved.job.result.verified_ids).toEqual(['C'])
  await open(chain)
  const repeated = await run()
  expect(repeated.result.families[0].options).toHaveLength(4)
  await expect(hint).toHaveCount(0)
})

test('串联变量按类核对，除外编号不随同类锁定，重开仍保留例外', async ({page})=>{
  const {modal,results,open,run,preview,apply} = await batch(page,'画通式 · 按类锁定',chainRows)
  await open(chain)
  const {result} = await run()
  expect(result.families).toHaveLength(1)
  const family = result.families[0]
  expect(family.options).toHaveLength(4)
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  await results.getByLabel('查看本类分子').selectOption('B')
  await expect(results.getByRole('img',{name:'分子 B'})).toBeVisible()
  await expect(results.getByRole('img',{name:/取值图/}).first()).toBeVisible()
  await button(results,'采用拆分方式 1（2 条）').click()
  await button(results,'本通式不采用此分子 · B').click()
  await modal.getByRole('checkbox',{name:'锁定本次选择的 1 条分配结果'}).check()
  const plan = await preview()
  expect(plan.request).toMatchObject({
    excluded_ids:['B'],lock:true,selections:[{family:family.key,option:family.options[0].key,ids:['A']}],
  })
  const saved = await apply(plan)
  expect(saved.assignment_decisions).toMatchObject([{id:'A',kind:'lock'}])
  expect(saved.job.result.unassigned_ids).toEqual(['B'])
  await open('')
  await expect(modal.getByLabel('选择已有通式')).toHaveCount(0)
  await modal.getByRole('button',{name:/^(载入|继续核对) 手绘通式 /}).click()
  const next = await run()
  expect(next.request.core).toBe(saved.revision.data.groups[0].core)
  expect(next.request.expected_head).toBe(saved.revision.id)
  expect(next.result.protected_ids).toContain('A')
  expect(next.result.excluded_ids).toContain('B')
  await results.getByLabel('查看本类分子').selectOption('B')
  await expect(button(results,'取消排除 · B')).toBeVisible()
})

test('同类可保留两种人工拆分方式，再次预览按编号复用，撤回其中一条不影响其他分子', async ({page})=>{
  const {results,open,run,preview,apply} = await batch(page,'画通式 · 跨版本拆分示例',chainRows)
  await open(chain)
  await run()
  await button(results,'采用拆分方式 1（2 条）').click()
  await results.getByLabel('查看本类分子').selectOption('B')
  await results.getByLabel('单独调整 B').selectOption({label:'拆分方式 2'})
  const first = await preview()
  expect(first.request.selections.map(item=>item.ids)).toEqual([['A'],['B']])
  const original = await apply(first)
  expect(original.job.result.verified_ids.slice().sort()).toEqual(['A','B'])

  await open(chain)
  const next = await run()
  expect(next.result.undoable_ids.slice().sort()).toEqual(['A','B'])
  await expect(results.getByLabel('单独调整 A')).toHaveValue(first.request.selections[0].option)
  await results.getByLabel('查看本类分子').selectOption('B')
  await expect(results.getByLabel('单独调整 B')).toHaveValue(first.request.selections[1].option)
  await results.getByText(/^撤回上次的拆分示例并恢复原拆分结果/).click()
  await results.getByRole('checkbox',{name:'撤回 B'}).check()
  const second = await preview()
  expect(second.request).toMatchObject({selections:[first.request.selections[0]],undo_ids:['B'],excluded_ids:[]})
  const afterUndo = await apply(second)
  expect(afterUndo.job.result.unassigned_ids).toEqual(['B'])
  expect(afterUndo.revision.data.groups[0].assignments).toEqual({A:original.revision.data.groups[0].assignments.A})
})

test('填写 X 位后请求使用明示元素，修改通式后旧结果不能再保存前检查', async ({page})=>{
  const {head,modal,results,input,open,run} = await batch(page,'画通式 · X 位预览',[
    'A,Fc1ccncc1','B,Fc1ccccc1',
  ])
  await open('Fc1cc[cH:1]cc1')
  await modal.getByText('原子变量 X（选填）').click()
  const atoms = modal.getByLabel('X 位取值')
  await expect(modal.getByText(/多位用分号分隔，如 X1=CH\/N；X2=O\/S/)).toBeVisible()
  await atoms.fill('X1=CH/N X2=O/S')
  await button(modal,'预览匹配结果').click()
  await expect(modal.getByRole('alert')).toContainText('不同位置之间用分号')
  await page.screenshot({path:test.info().outputPath('atom-separator.png')})
  await atoms.fill('X1=C/Z')
  await button(modal,'预览匹配结果').click()
  await expect(modal.getByRole('alert')).toContainText('X1 的选项只能使用')
  await atoms.fill('X1=C/N')
  const {request,result} = await run()
  expect(request.atom_choices).toEqual({X1:['C','N']})
  expect(result.auto_ids.slice().sort()).toEqual(['A','B'])
  await button(modal,'拆分设置').click()
  await input.fill('N#Cc1ccc([*:12])cc1')
  await expect(results).toHaveCount(0)
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toHaveCount(0)
  expect(await head()).toBeNull()
})

test('同一甲氧基取值存在两种双环定位时可以对照高亮，不能自动确定分配结果', async ({page})=>{
  const {open,run,results,modal,head} = await batch(page,'画通式 · 双环定位',['A,COc1cc2cc(OC)ccc2cc1'])
  await open('COc1cc2cc([*:4])ccc2cc1')
  const {result} = await run()
  expect(result.auto_ids).toEqual([])
  expect(result.families[0].options).toHaveLength(1)
  const image = results.getByRole('img',{name:'分子 A',exact:true})
  await expect(image).toHaveAttribute('src',/highlight=/)
  const first = await image.getAttribute('src')
  await button(results,'骨架位置示例 2').click()
  await expect(image).not.toHaveAttribute('src',first)
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  expect(await head()).toBeNull()
})

test('双相连首绘可统一选择位置，跨类切换保留逐类决定、例外和上次的拆分示例', async ({page})=>{
  const {modal,results,open,run,preview,apply} = await batch(page,'画通式 · 统一位置',[
    'A,c1cccnc1Nc2ccc(-c3ccc(C)cc3)cc2',
    'B,c1cccnc1Oc2ccc(-c3ccc(F)cc3)cc2',
    'C,c1cccnc1Cc2ccc(-c3ccc(Cl)cc3)cc2',
  ])
  const core = '[*:2][*:1]c1ncccc1'
  await open(core)
  const {result} = await run()
  expect(result.families).toHaveLength(3)
  const positions = results.getByLabel('批量设置切分位置')
  await expect(positions).toHaveValue('')
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  await results.getByText('比较取代基提取方式',{exact:true}).click()
  await button(results,'本地算法比较').click()
  await button(results,'查看方案 2 的分配结果').click()
  await button(results,'填入方案 2 的 3 条选择').click()
  await expect(positions).toHaveValue(result.position_choices[1].id)
  await expect(results).toContainText('按此位置选择 3 条')
  await positions.selectOption('before_last_unit')
  await expect(results).toContainText('按此位置选择 3 条')
  const first = result.families[0]
  const afterRing = result.position_choices.find(p=>p.id==='after_first_ring')
  const choice = first.options.findIndex(o=>o.key===afterRing.options_by_id.A)
  await button(results,'查看或调整例外').click()
  await button(results,'采用拆分方式 '+(choice+1)+'（1 条）').click()
  await expect(positions.locator('option').filter({hasText:'与已选相符'})).not.toHaveCount(0)
  await expect(positions.locator('option').filter({hasText:'条与已选不同'})).not.toHaveCount(0)
  expect(await results.textContent()).not.toMatch(/均相符。请核对是否沿用|种位置与已选的/)
  const third = results.locator('details.drawing-family').filter({hasText:/^第 3 类/})
  await third.getByText(/^第 3 类/).click()
  await button(third,'本通式不采用此分子 · C').click()
  await positions.selectOption('after_unit_1')
  await expect(results).toContainText('按此位置选择 1 条')
  const plan = await preview()
  expect(plan.request.excluded_ids).toEqual(['C'])
  const saved = await apply(plan)
  const parts = saved.revision.data.groups[0].assignments
  expect(parts.A).toEqual(first.options[choice].assignments.A)
  expect(parts.B).toContain('R1=O([*:1])[*:3]')
  expect(Object.keys(parts).sort()).toEqual(['A','B'])
  await open(core)
  const reopened=await run()
  // The two saved decisions and one exception leave no eligible position shortcut.
  expect(reopened.result.position_choices).toEqual([])
  expect(reopened.result.undoable_ids.sort()).toEqual(['A','B'])
  expect(reopened.result.excluded_ids).toEqual(['C'])
  await expect(positions).toHaveCount(0)
  await expect(results).toContainText('已排除 1 条')
  await expect(results).not.toContainText('按此位置选择 0 条')
  const second = await preview()
  expect(second.request.selections).toEqual(plan.request.selections)
  expect(second.request.excluded_ids).toEqual(['C'])
})

test('默认导入分开报告手绘和沿用原组，重开后仍能定位去向',async ({page})=>{
  const base = t=>'FC(F)(F)c1nc('+t+')ccc1Br'
  const rows = ['CO','CCCO','CCNCCO','C1CCC2(CC1)CCOCC2'].map((s,i)=>'ABCD'[i]+','+base(s))
  const {open,run,results,preview,apply,confirm} = await batch(page,'手绘与全稿的分母',rows,true)
  await open(base('[*:7][*:9]'))
  await run()
  const stats = '本图拟采用 1 / 4 · 整稿还原 4 / 4 · 未匹配中 1 条沿用原式 · 另有 2 条沿用原式'
  await expect(results.getByText(stats)).toBeVisible()
  const plan = await preview()
  await expect(confirm.locator('.drawing-metrics')).toContainText('本图拟采用 1 / 4')
  await expect(confirm.locator('.drawing-metrics')).toContainText('整稿还原 4 / 4')
  await expect(confirm.locator('.drawing-summary summary')).toContainText(/暂未匹配 1 条，均沿用原式.*另有 2 条沿用原式/)
  await apply(plan)
  await page.reload()
  await openSystemPaper(page)
  const saved = page.getByText('本图采用 1 / 4 · 未匹配中 1 条沿用原式 · 另有 2 条沿用原式 · 1 条核验有疑点',{exact:true})
  await expect(saved.locator('strong')).toHaveText('· 1 条核验有疑点')
  await saved.click()
  await expect(page.getByText('保存时可还原原分子 4 / 4')).toBeVisible()
  await expect(page.locator('.drawing-breakdown p').filter({hasText:'暂未匹配 · 沿用'})).toContainText('D')
})

test('手绘整批先核对偏好，无争议只需确认保存一次',async ({page})=>{
  const {open,run,results,modal,head} = await batch(page,'手绘自动核对',chainRows)
  await open(chain)
  await modal.getByText('设置拆分要求',{exact:true}).click()
  await modal.getByLabel('拆分要求（选填）').fill('R17为亚甲基，R26为单键直连')
  await run()
  await expect(results).toContainText('本图拟采用 2 / 2')
  await expect(results.locator('.drawing-totals')).not.toContainText('待选拆分方式')
  expect(await head()).toBeNull()
  await button(modal,'确认保存拆分结果').click()
  await expect(modal).toHaveCount(0)
  await expect.poll(head).not.toBeNull()
  await open(chain)
  const reopened=await run()
  expect(reopened.result.previous_batch_ids.sort()).toEqual(['A','B'])
})

test('手绘识别常规还原后的范围争议，展示直连和氢对照',async ({page})=>{
  const {open,run,results,modal,head} = await batch(page,'权利要求覆盖范围争议',['A,CCc1ccccc1','B,NNc1ccccc1'])
  await open('c1ccc([*:1][*:2])cc1')
  await run()
  await expect(results).toContainText('相同输入的其他写法')
  await expect(results.getByText(/额外结构 0 个/)).toHaveCount(2)
  await expect(button(modal,'确认保存拆分结果')).toHaveCount(0)
  expect(await head()).toBeNull()
})

test('后台只按需请求一次翻译，例外调整后迟到结果不填入，恢复不重发',async ({page})=>{
  const {open,run,results,modal,head} = await batch(page,'按需解释拆分方式',chainRows)
  await page.route('**/api/projects/*',async route=>{
    const response=await route.fetch()
    const body=await response.json()
    await route.fulfill({response,json:{...body,chain_ai_auto:true}})
  })
  await page.route('**/drawing',async route=>{
    const response=await route.fetch()
    const body=await response.json()
    await route.fulfill({response,json:{...body,ai_available:true}})
  })
  let reply, previewId, calls=0
  const waiting = new Promise(resolve=>{reply=resolve})
  await page.route('**/drawing/compare',async route=>{
    calls++
    expect(route.request().postDataJSON()).toMatchObject({interpret:true,include_structures:false,model_mode:'multi'})
    previewId=route.request().headers()['x-markush-preview']
    await waiting
    await route.fulfill({json:{note:'迟到的模型返回',trials:[],rounds:1}}).catch(()=>{})
  })
  await open(chain)
  await modal.getByText('设置拆分要求',{exact:true}).click()
  await modal.getByLabel('拆分要求（选填）').fill('靠近母核只留一小段，第二段不占原子')
  await expect(modal.getByLabel(/本机无法判定时允许/)).not.toBeChecked()
  await modal.getByLabel(/本机无法判定时允许/).check()
  await run()
  await expect(results).toContainText('正在后台核对')
  await expect.poll(()=>calls).toBe(1)
  await results.getByLabel('查看本类分子').selectOption('B')
  expect(previewId).toMatch(/^[a-f0-9]{32}$/)
  const cancelled=page.waitForResponse('**/api/ai/previews/'+previewId+'/cancel')
  try {
    await button(results,'本通式不采用此分子 · B').click()
    expect((await cancelled).ok()).toBe(true)
  } finally { reply() }
  await expect(results).not.toContainText('迟到的模型返回')
  await button(results,'取消排除 · B').click()
  await expect(results).not.toContainText('迟到的模型返回')
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  await page.reload()
  await openScaffold(page)
  await button(page,'自定义通式并批量提取取代基').click()
  await button(modal,'恢复上次通式和候选').click()
  await expect(results).toBeVisible()
  await expect(modal.getByLabel('拆分要求（选填）')).toHaveValue('')
  expect(calls).toBe(1)
  expect(await head()).toBeNull()
})

test('图中位点显示名互换后按可见名称比较和展示取值',async ({page})=>{
  const {open,run,results,modal,head} = await batch(page,'通式显示名重排',['A,COCc1ccccc1'])
  await open('c1ccc([*:1][*:2])cc1 |$;;;;R2;R1;;$|')
  await modal.getByText('设置拆分要求',{exact:true}).click()
  const preference = modal.getByLabel('拆分要求（选填）')
  await preference.fill('R1为亚甲基')
  await run()
  await expect(button(modal,'确认保存拆分结果')).toHaveCount(0)
  await button(modal,'拆分设置').click()
  await preference.fill('R2为亚甲基，R1为甲氧基')
  await run()
  await expect(button(modal,'确认保存拆分结果')).toBeVisible()
  const terms=results.locator('.drawing-option.selected .drawing-term strong')
  await expect(terms).toHaveCount(2)
  expect(await terms.allTextContents()).toEqual(['R2','R1'])
  expect(await head()).toBeNull()
})

test('暂存我的偏好和例外后跨标签恢复，重新检查，不恢复锁或传输授权',async ({page})=>{
  const {open,run,results,modal,preview,head} = await batch(page,'手绘暂存与恢复',chainRows)
  let requests=0
  page.on('request',r=>{ if (r.url().endsWith('/drawing/compare')) requests++ })
  await open(chain)
  const text='R17为亚甲基，R26为单键直连'
  await modal.getByText('设置拆分要求',{exact:true}).click()
  await modal.getByLabel('拆分要求（选填）').fill(text)
  await run()
  await results.getByLabel('查看本类分子').selectOption('B')
  await button(results,'本通式不采用此分子 · B').click()
  await modal.getByLabel(/锁定本次选择/).check()
  await button(modal,'暂存并退出').click()
  await expect(modal).toHaveCount(0)
  expect(await head()).toBeNull()
  const other=await page.context().newPage()
  try {
    await other.goto(page.url())
    await button(other,'切换项目').click()
    await other.getByRole('dialog',{name:'切换项目'}).getByText('手绘暂存与恢复',{exact:true}).click()
    await openScaffold(other)
    await button(other,'自定义通式并批量提取取代基').click()
    await expect(other.getByText(/暂存逐条选择 1 条，排除 1 条/)).toBeVisible()
    await button(other,'恢复暂存的选择').click()
    await expect(other.getByLabel('拆分要求（选填）')).toHaveValue(text)
    await expect(other.getByText(/已恢复暂存的偏好/)).toBeVisible()
    await expect(other.getByLabel(/锁定本次选择/)).not.toBeChecked()
    await open('')
    await button(modal,'恢复暂存的选择').click()
    await expect(results).toContainText('已排除 1 条')
    await button(other,'暂存并退出').click()
    await expect(other.getByRole('dialog',{name:'自定义通式并批量提取取代基'})).toHaveCount(0)
    await button(modal,'暂存并退出').click()
    await expect(modal).toContainText('另一窗口已暂存新选择')
    const plan=await preview()
    expect(plan.request).toMatchObject({excluded_ids:['B'],lock:false,instruction:text})
    expect(plan.request.selections[0].ids).toEqual(['A'])
    expect(requests).toBe(0)
    expect(await head()).toBeNull()
  } finally { await other.close() }
})

test('跨类共同氮边界一次填入并保存前检查，保留其它分子',async ({page})=>{
  const tails=['C(=O)NC2CCOCC2','S(=O)(=O)NCC','C(=O)Nc2ncccn2','C(=O)N(C)CC']
  const rows=tails.map((tail,i)=>'T'+i+',COc1nc('+tail+')cc(Br)c1')
  const {open,run,results,preview,head}=await batch(page,'跨系列分配结果核对',rows)
  await open('COc1nc([*:8][*:13])cc(Br)c1')
  await run()
  await button(results,'酰胺或磺酰胺氮归 R8 · 填入 3 条').click()
  const plan=await preview()
  expect(plan.request.selections.flatMap(p=>p.ids).sort()).toEqual(['T0','T1','T2'])
  expect(plan.request.learned_ids?.sort()).toEqual(['T0','T1','T2'])
  expect(plan.request.manual_ids).toBeUndefined()
  expect(plan.response.strict.after).toBe(3)
  expect(await head()).toBeNull()
})

test('共同切口只参照明确勾选的示范，填入的其他编号不是新示范', async ({page})=>{
  const tails=['C(=O)NC2CCOCC2','S(=O)(=O)NCC','C(=O)Nc2ncccn2','C(=O)N(C)CC']
  const rows=tails.map((tail,i)=>'T'+i+',COc1nc('+tail+')cc(Br)c1')
  const {open,run,results,preview,apply}=await batch(page,'共同切口示范边界',rows)
  const core='COc1nc([*:8][*:13])cc(Br)c1'
  await open(core)
  const response=page.waitForResponse(r=>r.url().endsWith('/drawing/assist'))
  const {result}=await run()
  const [group]=(await (await response).json()).shared
  const choice=group.choices.find(item=>item.label==='R8')
  const pick=choice.picks.find(p=>p.ids.includes('T0'))
  const index=result.families.findIndex(f=>f.key===pick.family)
  const family=result.families[index]
  const panel=results.locator('details.drawing-family').filter({hasText:new RegExp('^第 '+(index+1)+' 类')})
  if(!await panel.evaluate(item=>item.open))await panel.locator('summary').first().click()
  if(family.ids.length>1){
    await panel.getByLabel('查看本类分子').selectOption('T0')
    await panel.getByLabel('单独调整 T0').selectOption(pick.option)
  }else{
    const n=family.options.findIndex(o=>o.key===pick.option)+1
    await button(panel,'采用拆分方式 '+n+'（1 条）').click()
  }
  const shared=results.getByRole('region',{name:'共同切口'})
  await expect(shared).toContainText('2 条待选')
  expect(await shared.textContent()).not.toMatch(/可供参照|与参照一致/)
  const demo=results.getByRole('checkbox',{name:'将 T0 作为示范'})
  await demo.check()
  await expect(shared).toContainText('T0 可供参照')
  await expect(shared).toContainText('与参照一致')
  await demo.uncheck()
  await expect(shared).not.toContainText('与参照一致')
  await button(shared,'酰胺或磺酰胺氮归 R8 · 填入 2 条').click()
  const plan=await preview()
  expect(plan.request.manual_ids).toEqual(['T0'])
  expect(plan.request.learned_ids.sort()).toEqual(['T1','T2'])
  await apply(plan)
  await open(core)
  const reopened=await run()
  expect(reopened.result.previous_batch_ids.sort()).toEqual(['T1','T2'])
  await expect(results.getByRole('checkbox',{name:/作为示范/})).toHaveCount(0)
})

test('明确采用直连前独立保存前检查，重开后可切换到末端氢',async ({page})=>{
  const {open,run,results,confirm,head,apply,preview}=await batch(page,'整批直连回读',['A,CCc1ccccc1','B,NNc1ccccc1'])
  const core='c1ccc([*:1][*:2])cc1'
  await open(core)
  await run()
  const response=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'))
  await button(results,'保存前检查R1 取单键直连').click()
  const reply=await response
  await expect(confirm).toContainText('整批将改为R1 取单键直连')
  expect(await head()).toBeNull()
  const data=await reply.json()
  expect(data.strict.extra_count).toBe(0)
  const saved=await apply({response:data,request:reply.request().postDataJSON()})
  expect(saved.job.result.verified_ids.sort()).toEqual(['A','B'])
  await open(core)
  const reopened=await run()
  expect(reopened.result.previous_batch_ids.sort()).toEqual(['A','B'])
  const card=results.locator('.drawing-option').filter({hasText:'R2 取末端 H'})
  await card.getByText(/整类改用拆分方式 .*替换 2 条/).click()
  await expect(card).toContainText('将替换已选或暂不采用的编号 A、B')
  await card.getByRole('button',{name:/确认改用拆分方式/}).click()
  const other=await preview()
  expect(other.response.strict.extra_count).toBe(0)
  const changed=await apply(other)
  expect(changed.revision.data.groups[0].assignments).not.toEqual(saved.revision.data.groups[0].assignments)
  expect(changed.job.result.verified_ids.sort()).toEqual(['A','B'])
})

test('明确双键构型的输入只提供改图复算，不替用户修改',async ({page})=>{
  const {open,run,results,head,input}=await batch(page,'未标明双键',['A,N#Cc1nc(/C=C/Cl)cc(Br)c1'])
  const core='N#Cc1nc(C=C[*:12])cc(Br)c1'
  await open(core)
  await run()
  await expect(input).toHaveValue(core)
  await button(results,'按此构型重新预览').click()
  await expect(input).not.toHaveValue(core)
  await expect(results).toContainText('自动匹配 1 条')
  expect(await head()).toBeNull()
})

test('单独暂不采用在批量设置切分位置和暂存恢复之后仍有效',async ({page})=>{
  const {open,run,results,modal,preview,head}=await batch(page,'手工留空保护',[
    'A,N#Cc1cc(F)cc(CNC)c1','B,N#Cc1cc(F)cc(CNO)c1'])
  await open('N#Cc1cc(F)cc([*:1][*:2])c1')
  const {result}=await run()
  await button(results,'采用拆分方式 1（2 条）').click()
  await results.getByLabel('单独调整 A').selectOption('')
  await results.getByLabel('批量设置切分位置').selectOption(result.position_choices[0].id)
  await expect(results).toContainText('已明确暂不采用 1 条')
  await button(modal,'暂存并退出').click()
  await expect(modal).toHaveCount(0)
  await open('')
  await button(modal,'恢复暂存的选择').click()
  await expect(results.getByLabel('单独调整 A')).toHaveValue('')
  const plan=await preview()
  expect(plan.request.selections.flatMap(p=>p.ids)).toEqual(['B'])
  expect(await head()).toBeNull()
})

test('手动停止等待后不再展示后台建议',async ({page})=>{
  const {open,run,results,modal,head}=await batch(page,'停止模型等待',chainRows)
  for (const [pattern,flag] of [['**/api/projects/*','chain_ai_auto'],['**/drawing','ai_available']]) {
    await page.route(pattern,async route=>{
      const response=await route.fetch()
      await route.fulfill({response,json:{...await response.json(),[flag]:true}})
    })
  }
  let release
  const waiting=new Promise(resolve=>{release=resolve})
  await page.route('**/drawing/compare',async route=>{
    await waiting
    await route.fulfill({json:{note:'取消后答复',trials:[],rounds:1}}).catch(()=>{})
  })
  await open(chain)
  await modal.getByText('设置拆分要求',{exact:true}).click()
  await modal.getByLabel('拆分要求（选填）').fill('只需要留很小一段')
  await expect(modal.getByLabel(/本机无法判定时允许/)).not.toBeChecked()
  await modal.getByLabel(/本机无法判定时允许/).check()
  await run()
  try { await button(results,'停止等待').click() }
  finally { release() }
  await expect(results).toContainText('已停止等待')
  await expect(results).not.toContainText('取消后答复')
  expect(await head()).toBeNull()
})

test('偏好未核实时不把唯一常规切口视作自动采用',async ({page})=>{
  const {open,run,results,modal,head}=await batch(page,'常规切口补充核对',['A,NCc1cccc(Cl)c1','B,BrCc1cccc(Cl)c1'])
  await open('Clc1cccc([*:3][*:6])c1')
  await modal.getByText('设置拆分要求',{exact:true}).click()
  await modal.getByLabel('拆分要求（选填）').fill('按另一个项目的习惯拆开')
  const {request,result}=await run()
  expect(request.check_cut_preference).toBe(true)
  expect(result.auto_ids).toHaveLength(0)
  await expect(results).not.toContainText('自动匹配 0 条')
  await expect(results).toContainText('待选拆分方式 2 条')
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  expect(await head()).toBeNull()
})

test('首绘同时保存前检查已列组合，明确选择后只生成一个限定稿',async ({page})=>{
  const {root,head,open,run,preview,confirm}=await batch(page,'首绘取代基组合限制',[
    'A,Fc1nc(Br)cc(OC)c1','B,Fc1nc(Cl)cc(OCC)c1','C,Fc1nc(I)cc(OCCC)c1',
  ])
  await open('Fc1nc([*:12])cc([*:9])c1')
  await run()
  const plan=await preview()
  const checkbox=confirm.getByRole('checkbox',{name:/限制变量组合/})
  await expect(checkbox).not.toBeChecked()
  await expect(confirm).toContainText(/额外结构.*共发现 6 个/)
  await checkbox.check()
  await button(confirm,'返回修改').click()
  expect(await head()).toBeNull()
  await preview()
  await expect(checkbox).not.toBeChecked()
  await checkbox.check()
  await expect(confirm).toContainText(plan.response.limited.limit_paragraphs[0].text)
  await button(confirm,'确认按已列组合保存').click()
  await expect(confirm).toHaveCount(0)
  const result = await (await page.request.get(root+'/revisions/'+await head())).json()
  expect(result.job.result.draft_scope).toMatchObject({complete:true,extra_count:0})
  expect(result.revision.data.write_combination_limits).toBe(true)
  expect((await (await page.request.get(root)).json()).versions).toHaveLength(1)
})

test('大域续算支持暂停、刷新和恢复且不改正文',async ({page})=>{
  test.setTimeout(120000)
  const terms=['F','Cl','Br','I','C','CC','OC']
  const rows=terms.map((v,i)=>'D'+i+',N#Cc1nc('+v+')c('+v+')c('+v+')c1'+v)
  const {root,batch_id,head}=await batch(page,'大域核算续算',rows)
  const group={name:'G',core:'N#Cc1nc([*:1])c([*:2])c([*:3])c1[*:4]',
    assignments:Object.fromEntries(terms.map((v,i)=>['D'+i,[1,2,3,4].map(s=>'[*:'+s+']'+v)]))}
  const save=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'大域',groups:[group]}})
  expect(save.ok()).toBeTruthy()
  const {revision_id}=await save.json()
  const get=async()=>await (await page.request.get(root+'/revisions/'+revision_id)).json()
  await expect.poll(async()=>(await get()).job.status,{timeout:20000}).toBe('done')
  const initial=await get()
  expect(initial.can_continue_scope).toBe(true)
  const resume=button(page,'继续核算权利要求覆盖范围')
  async function visit() {
    await page.reload()
    await openSystemPaper(page)
    await page.getByRole('button',{name:/^权利要求覆盖范围/}).first().click()
    await expect(resume).toBeVisible()
  }
  await visit()
  const first=page.waitForResponse(r=>r.url().endsWith('/scope/continue'))
  await resume.click()
  await button(page,'暂停核算').click()
  const progress=await (await first).json()
  expect(progress.resumable).toBe(true)
  await expect(resume).toBeEnabled({timeout:20000})
  await visit()
  const panel=page.getByRole('region',{name:'权利要求覆盖范围',exact:true})
  expect((await get()).job.result.draft_scope.continuation.proofs).toBe(progress.progress.proofs)
  await expect(panel).not.toContainText('条核验记录')
  await resume.click()
  await expect(panel).toContainText('2394 个输入以外的结构',{timeout:65000})
  await expect(resume).toHaveCount(0)
  expect(await head()).toBe(revision_id)
  const final=await get()
  expect(final.job.result.draft_scope).toMatchObject({complete:true,extra_count:2394})
  expect(final.revision.data).toEqual(initial.revision.data)
})

test('首绘补位仅本机预览，返回原图后仍可选择补位并核对权利要求覆盖范围',async ({page},testInfo)=>{
  const {head,modal,input,results,open,run,preview,apply}=await batch(page,'首绘补位预览',[
    'A,COc1ncc(F)cc1','B,COc1ncc(Br)cc1Cl','C,COc1ncc(O)cc1C#N'])
  const core='COc1ncc([*:5])cc1'
  const hint=results.getByRole('region',{name:'补位预览建议'})
  const probe=button(hint,'补入 R1 重新预览')
  const requests=[]
  page.on('request',r=>{
    if (r.method()==='POST'&&r.url().includes('/drawing')) requests.push(r.url().split('/drawing')[1])
  })
  await open(core)
  await run()
  await expect(input).toHaveValue(core)
  await expect(results).toContainText('自动匹配 1 条')
  await expect(hint).toContainText('新增还原编号：B、C')
  await expect(hint).toContainText('原已还原的 1 条在 R1 填氢（H）')
  await expect(hint).toContainText('请复核组合限制')
  const picture=hint.getByRole('img',{name:'补入 R1 的建议通式'})
  await picture.scrollIntoViewIfNeeded()
  await expect.poll(()=>picture.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  await hint.screenshot({path:testInfo.outputPath('missing-site.png')})
  await button(results,'按编号查看').click()
  await results.getByLabel('查看自动匹配结果').fill('A')
  await button(results,'本通式不采用此分子 · A').click()
  await expect(hint).toHaveCount(0)
  await button(results,'取消排除 · A').click()
  await probe.click()
  await expect(input).toHaveValue(core+'[*:1]')
  await expect(results).toContainText('自动匹配 3 条')
  await expect(hint).toHaveCount(0)
  expect(await head()).toBeNull()
  await button(modal,'返回原通式').click()
  await expect(input).toHaveValue(core)
  await expect(results).toContainText('自动匹配 1 条')
  // Each matching trial also reads its local fragment options. Returning to
  // the first trial must not start another trial, save it, or invoke a model.
  expect(requests).toEqual(['','/assist','/fragment-choices','','/assist','/fragment-choices'])
  await probe.click()
  await expect(results).toContainText('自动匹配 3 条')
  expect(await head()).toBeNull()
  const plan=await preview()
  expect(plan.response.strict.extra_count).toBe(6)
  const saved=await apply(plan)
  expect(saved.job.result.verified_ids.sort()).toEqual(['A','B','C'])
  await open(core)
  await run()
  await expect(hint).toHaveCount(0)
})

test('首绘补位失败可退回，补位成功也不外发或替换原图的恢复入口',async ({page})=>{
  const {head,input,modal,open,results,run}=await batch(page,'首绘补位临时预览',[
    'I,N#Cc1nnc(OC)c2ccccc12','II,N#Cc1nnc(F)c2cc(Br)ccc12'])
  const core='N#Cc1nnc([*:4])c2ccccc12'
  let external=0
  for (const [pattern,flag] of [['**/api/projects/*','chain_ai_auto'],['**/drawing','ai_available']]) {
    await page.route(pattern,async route=>{
      const response=await route.fetch()
      await route.fulfill({response,json:{...await response.json(),[flag]:true}})
    })
  }
  await page.route('**/drawing/compare',async route=>{
    external++
    await route.abort()
  })
  await open(core)
  await modal.getByText('设置拆分要求',{exact:true}).click()
  const consent=modal.getByRole('checkbox',{name:/本机无法判定时允许/})
  await expect(consent).not.toBeChecked()
  await consent.check()
  await run()
  const probe=button(results,'补入 R1 重新预览')
  await button(modal,'拆分设置').click()
  await expect(consent).not.toBeChecked()
  await page.route('**/drawing',route=>route.fulfill({status:503,json:{detail:'未完成补位'}}),{times:1})
  await probe.click()
  await expect(modal.getByRole('alert')).toContainText('未完成补位')
  await button(modal,'返回原通式').click()
  await expect(input).toHaveValue(core)
  await expect(results).toContainText('自动匹配 1 条')
  await page.route('**/drawing/assist',async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),follow_up:'F1'}})
  },{times:1})
  await probe.click()
  await expect(results).toContainText('自动匹配 2 条')
  await button(modal,'拆分设置').click()
  await expect(consent).not.toBeChecked()
  await open('')
  await button(modal,'恢复上次通式和候选').click()
  await expect(results).toContainText('自动匹配 1 条')
  await expect(input).toHaveValue(core)
  expect(external).toBe(0)
  expect(await head()).toBeNull()
})

const lessonCore = 'O=C1CCCCN1c1cc([*:7][*:4])ccc1Cl'
const lessonRows = ['CCO','CCN','CCF'].map((tail,i)=>'ABC'[i]+','+lessonCore.replace('[*:7][*:4]',tail))
const firstCarbon = (family,id)=>family.options.find(o=>o.assignments[id].includes('R7=C([*:1])[*:7]')).key

test('拆分示例按完整切口在本机复验，不覆盖例外，确认前不改选项',async ({page})=>{
  const {open,run,results,preview,head} = await batch(page,'结构核对拆分示例',lessonRows)
  await open(lessonCore)
  const {result} = await run()
  const requests=[]
  page.on('request',r=>{if (r.url().endsWith('/drawing/compare')) requests.push(r.postDataJSON())})
  const family = result.families[0]
  await results.getByLabel('单独调整 A').selectOption(firstCarbon(family,'A'))
  await results.getByLabel('将 A 作为示范').check()
  const advice = results.getByRole('region',{name:'核对拆分示例'})
  await expect(advice).toContainText('仅亚甲基')
  await expect(advice).toContainText('另外 2 条')
  await expect(advice.getByRole('region',{name:'建议取值核对'})).toBeVisible()
  await advice.getByLabel('核对建议编号').selectOption('C')
  await expect(advice.getByRole('img',{name:'对比分子 C'})).toBeVisible()
  await expect(advice.locator('.drawing-term').filter({ hasText: /^R7CH₂$/ })).toBeVisible()
  await expect(advice.getByRole('img', { name: 'R7 取值图' })).toHaveCount(0)
  await results.getByLabel('查看本类分子').selectOption('B')
  await expect(results.getByLabel('单独调整 B')).toHaveValue('')
  await results.getByLabel('查看本类分子').selectOption('C')
  await button(results,'本通式不采用此分子 · C').click()
  await results.getByLabel('查看本类分子').selectOption('B')
  await expect(advice).toContainText('另外 1 条')
  expect(requests.length).toBe(2)
  expect(requests.every(r=>r.propagate&&!r.use_model&&!r.interpret)).toBe(true)
  await button(advice,'按示例填入另外 1 条').click()
  await expect(advice).toHaveCount(0)
  await expect(results.getByLabel('单独调整 B')).toHaveValue(firstCarbon(family,'B'))
  const plan = await preview()
  expect(plan.request.excluded_ids).toEqual(['C'])
  expect(plan.request.selections.flatMap(s=>s.ids).sort()).toEqual(['A','B'])
  expect(await head()).toBeNull()
})

test('显示逐行复验反馈，确认才填入各类的实际拆分方式',async ({page})=>{
  await page.setViewportSize({width:1366,height:768})
  const {open,run,results,modal,preview,head} = await batch(page,'切口条件二次预览',lessonRows)
  for (const [url,flag] of [['**/api/projects/*','chain_ai_auto'],['**/drawing','ai_available']]) {
    await page.route(url, async route=>{
      const response = await route.fetch()
      await route.fulfill({response,json:{...await response.json(),[flag]:true}})
    })
  }
  let release
  const pending = new Promise(resolve=>{release=resolve})
  await page.route('**/drawing/compare',async route=>{
    expect(route.request().postDataJSON()).toMatchObject({interpret:true,use_model:true,include_structures:false})
    const picks = await pending
    await route.fulfill({json:{trials:[],rounds:2,interpretation:{conditions:{R7:'仅亚甲基'},trial:null},
      history:[{status:'ok',tool:'match',unique:0,ambiguous:3,unmatched:0},
        {status:'ok',tool:'match',unique:3,ambiguous:0,unmatched:0}],
      combined:{ids:['A','B','C'],picks,after:3,extra_count:0,scope_complete:true}}})
  })
  await open(lessonCore)
  await modal.getByText('设置拆分要求',{exact:true}).click()
  await modal.getByLabel('拆分要求（选填）').fill('R7 请只拿靠母核的一个亚甲基')
  await expect(modal.getByLabel(/本机无法判定时允许/)).not.toBeChecked()
  await modal.getByLabel(/本机无法判定时允许/).check()
  const {result} = await run()
  const picks = result.families.map(f=>({family:f.key,option:firstCarbon(f,f.ids[0]),ids:f.ids}))
  release(picks)
  await expect(results).toContainText('3 条拆分方式唯一')
  await expect(results).toContainText('本次偏好 · R7 请只拿靠母核的一个亚甲基')
  const sample=results.getByRole('region',{name:'建议取值核对'})
  // Match preview now starts on fragment choices. The footer shortcut must
  // bring both the proposal and its evidence into view before confirmation.
  await expect(button(modal,'查看建议 · 3 条')).toBeInViewport({ratio:1})
  await button(modal,'查看建议 · 3 条').click()
  await expect(results.getByRole('region',{name:'WorkBuddy 建议'})).toBeFocused()
  await expect(button(results,'确认理解并填入 3 类共 3 条')).toBeInViewport({ratio:1})
  await expect(sample).toBeInViewport({ratio:1})
  await expect(results).toContainText('第 3 类拆分方式')
  await expect(results.locator('.drawing-picks span')).toHaveCount(3)
  await expect(results.getByText(/^第 3 类拆分方式 .* · C$/)).toBeVisible()
  await sample.getByLabel('核对建议编号').selectOption('C')
  await expect(sample).toContainText('第 3 类')
  const fragment=sample.getByRole('img',{name:'R4 取值图'})
  await expect(fragment).toBeVisible()
  expect((await fragment.boundingBox()).height).toBeGreaterThanOrEqual(118)
  await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
  await button(results,'确认理解并填入 3 类共 3 条').click()
  const plan = await preview()
  expect(plan.request.selections).toEqual(picks)
  expect(plan.request.learned_ids?.sort()).toEqual(['A','B','C'])
  expect(plan.request.manual_ids).toBeUndefined()
  expect(await head()).toBeNull()
})

test('一条单独改选后优先仅应用于未选的，整类替换先列出差异',async ({page})=>{
  const {open,run,results,preview,head} = await batch(page,'保护单行决定',lessonRows)
  await open(lessonCore)
  const {result} = await run()
  const family = result.families[0]
  const a = results.getByLabel('单独调整 A')
  await a.selectOption(family.options[0].key)
  await button(results,'拆分方式 2 · 仅应用于未选的 2 条').click()
  await expect(a).toHaveValue(family.options[0].key)
  const replace = results.getByText('整类改用拆分方式 2 · 替换 1 条',{exact:true})
  await replace.click()
  await expect(results).toContainText('将替换已选或暂不采用的编号 A')
  await expect(a).toHaveValue(family.options[0].key)
  await button(results,'确认改用拆分方式 2（3 条）').click()
  await expect(a).toHaveValue(family.options[1].key)
  const plan = await preview()
  expect(plan.request.selections).toEqual([{family:family.key,option:family.options[1].key,ids:['A','B','C']}])
  expect(await head()).toBeNull()
})

test('输入改动撤销与同任务复算恢复本轮选择和排除，但不恢复锁定',async ({page})=>{
  const {open,run,results,modal,input,preview,head} = await batch(page,'保护临时手选',lessonRows)
  const preference = modal.getByLabel('拆分要求（选填）')
  await open(lessonCore)
  const {result} = await run()
  const choice = firstCarbon(result.families[0],'A')
  const a = results.getByLabel('单独调整 A')
  await a.selectOption(choice)
  await results.getByLabel('将 A 作为示范').check()
  await expect(button(modal,'可按示例批量应用 2 条 · 查看')).toBeVisible()
  await button(modal,'可按示例批量应用 2 条 · 查看').click()
  await expect(results.getByRole('region',{name:'核对拆分示例'})).toBeInViewport()
  await results.getByLabel('查看本类分子').selectOption('C')
  await button(results,'本通式不采用此分子 · C').click()
  await results.getByLabel('查看本类分子').selectOption('A')
  await modal.getByLabel('锁定本次选择的 1 条分配结果').check()
  await button(modal,'拆分设置').click()
  await preference.fill('。')
  await expect(results).toHaveCount(0)
  await preference.fill('')
  await run()
  await expect(a).toHaveValue(choice)
  await expect(results).toContainText('已排除 1 条')
  await expect(modal.getByLabel('锁定本次选择的 1 条分配结果')).not.toBeChecked()
  await button(modal,'拆分设置').click()
  await input.fill('c1cccc')
  await button(modal,'撤销修改并恢复选择').click()
  await expect(results).toBeVisible()
  await expect(a).toHaveValue(choice)
  const plan = await preview()
  expect(plan.request.excluded_ids).toEqual(['C'])
  expect(plan.request.selections[0].ids).toEqual(['A'])
  expect(plan.request.lock).toBe(false)
  expect(await head()).toBeNull()
})

test('全类排除后只提示排除，恢复后仍可重新加入',async ({page})=>{
  const {open,run,results} = await batch(page,'全类排除',lessonRows)
  await open(lessonCore)
  await run()
  const family = results.locator('.drawing-family').filter({hasText:'第 1 类 · 3 条'})
  for (const id of ['A','B','C']) {
    await family.getByLabel('查看本类分子').selectOption(id)
    await button(family,'本通式不采用此分子 · '+id).click()
  }
  await expect(family).toContainText('已排除 3 条')
  await expect(family).not.toContainText('待选择')
  await expect(family.getByRole('button',{name:/采用拆分方式/})).toHaveCount(0)
  await family.getByLabel('查看本类分子').selectOption('B')
  await button(family,'取消排除 · B').click()
  await expect(family).toContainText('待选择 1 条')
  await expect(button(family,'采用拆分方式 1（1 条）')).toBeEnabled()
})

test('首绘 X 建议在本机重试并回原图，只有确认后才保存',async ({page})=>{
  const {open,run,results,modal,input,head,preview} = await batch(page,'元素位建议',[
    'A,N#Cc1cc(Cl)cc(OC)c1','B,N#Cc1nc(Cl)cc(Br)c1',
  ])
  const core = 'N#Cc1cc(Cl)cc([*:1])c1'
  await open(core)
  await run()
  const hint = results.getByRole('region',{name:'补位预览建议'})
  await expect(hint).toContainText('X1 可取 CH 或 N')
  await expect(hint).not.toContainText('填氢')
  const retry = button(hint,'补入 X1 重新预览')
  const job = page.waitForResponse(r=>r.url().endsWith('/drawing')&&r.request().method()==='POST')
  await retry.click()
  expect((await job).request().postDataJSON().atom_choices).toEqual({X1:['CH','N']})
  await expect(results).toContainText('自动匹配 2 条')
  await button(modal,'拆分设置').click()
  await modal.getByText('原子变量 X（选填）',{exact:true}).click()
  await expect(modal.getByLabel('X 位取值')).toHaveValue('X1=CH/N')
  await button(modal,'返回原通式').click()
  await expect(input).toHaveValue(core)
  await expect(modal.getByLabel('X 位取值')).toHaveValue('')
  await retry.click()
  await expect(results).toContainText('自动匹配 2 条')
  const plan = await preview()
  expect(plan.response.strict.extra_count).toBe(2)
  expect(await head()).toBeNull()
})

test('恢复暂存不自动拆分示例，主动重选后才复验其余分子',async ({page})=>{
  const {open,run,results,modal,preview,head}=await batch(page,'重新拆分示例',lessonRows)
  await open(lessonCore)
  const {result}=await run()
  const family=result.families[0]
  const choice=firstCarbon(family,'A')
  const input=results.getByLabel('单独调整 A')
  await input.selectOption(choice)
  await results.getByLabel('将 A 作为示范').check()
  const advice=results.getByRole('region',{name:'核对拆分示例'})
  await expect(advice).toContainText('另外 2 条')
  await button(modal,'暂存并退出').click()
  await expect(modal).toHaveCount(0)
  await page.reload()
  await openScaffold(page)
  await button(page,'自定义通式并批量提取取代基').first().click()
  const requests=[]
  page.on('request',r=>{if (r.url().endsWith('/drawing/compare')) requests.push(r.postDataJSON())})
  await button(modal,'恢复暂存的选择').click()
  await expect(input).toHaveValue(choice)
  await input.selectOption('')
  await expect(results).toContainText('已明确暂不采用 1 条')
  await input.selectOption(choice)
  await results.getByLabel('将 A 作为示范').check()
  await expect(advice).toContainText('另外 2 条')
  expect(requests).toHaveLength(1)
  expect(requests[0].propagate).toBe(true)
  await button(advice,'按示例填入另外 2 条').click()
  await expect(advice).toHaveCount(0)
  const saved=await preview()
  expect(saved.request.selections.flatMap(p=>p.ids).sort()).toEqual(['A','B','C'])
  expect(await head()).toBeNull()
})

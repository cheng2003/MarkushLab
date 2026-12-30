import {readFileSync} from 'node:fs'
import {compounds,csvFile} from './fixtures/workspace-import.js'
import {test,expect} from '@playwright/test'
import {login,createProject,waitJob} from './fixtures/project.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Local automation only')
test.use({viewport:{width:1366,height:768}})
const source=`ID,SMILES
001,COc1ccc(F)cc1
010,CCOc1ccc(F)cc1
011,CCCOc1ccc(F)cc1
021,COC1CCCCC1
022,CCOC1CCCCC1
023,CCCOC1CCCCC1
024,CCCCOC1CCCCC1
025,CCCCCOC1CCCCC1
090,bad`
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const goal=(page,id)=>page.getByRole('group',{name:'生成目标'}).getByRole('radio',
  {name:{single:'单一通式',series:'系列分组'}[id],exact:true})
const cards=page=>page.locator('.ds-option')
const selectedSingle=page=>page.locator('.ds-single[aria-pressed=true]')
async function openAlternatives(page){
  const list=page.locator('.ds-more')
  await expect(list).toBeVisible({timeout:45000})
  if(await list.getAttribute('open')===null)await list.locator('summary').click()
  await expect(list.locator('.ds-single').first()).toBeVisible()
}
async function checkSingle(page){
  await expect(selectedSingle(page)).toBeVisible({timeout:45000})
  await expect(page.locator('.ds-single:visible')).toHaveCount(1)
  await expect(page.locator('.ds-groups,.ds-group,.ds-select')).toHaveCount(0)
  await expect(page.locator('.ds-list')).not.toContainText('整套分组')
  await expect(button(page,'核对整套分组')).toHaveCount(0)
}
async function checkSeries(page,n){
  await expect(page.locator('.ds-groups .ds-group')).toHaveCount(n)
  await expect(page.locator('.ds-single,.ds-more')).toHaveCount(0)
  await expect(button(page,'预览匹配结果')).toHaveCount(0)
  await expect(button(page,'核对整套分组')).toBeVisible()
}
async function choosePartial(page){
  await openAlternatives(page)
  await page.locator('.ds-more .ds-single').filter({hasText:'未匹配 5'}).first().click()
  await expect(selectedSingle(page)).toContainText('未匹配 5')
}
const tiles=page=>page.locator('.rv-tiles article')

async function prepare(page,info,csv=source,seed){
  const issues=[]
  page.on('pageerror',e=>issues.push(e.message))
  page.on('request',r=>{
    if(/^https?:/.test(r.url())&&new URL(r.url()).hostname!=='127.0.0.1')issues.push('Unexpected network')
  })
  await login(page)
  const id=await createProject(page,info.title)
  await page.getByLabel('导入清单',{exact:true}).setInputFiles({
    name:'batch.csv',mimeType:'text/csv',buffer:Buffer.from(csv)})
  if(seed){
    await expect(button(page,'全自动生成')).toBeVisible()
    await seed('/api/projects/'+id)
    await page.reload()
  }
  await button(page,'全自动生成').click()
  return async()=>{
    expect(issues).toEqual([])
    const state=await (await page.request.get('/api/projects/'+id)).json()
    expect(state.project.head_id).toBeNull()
    expect(state.versions).toHaveLength(0)
    return state.jobs
  }
}

test('首稿前主动搜单图、延长和切换目标，刷新后恢复选中的方案',async({page},info)=>{
  const check=await prepare(page,info)
  await expect(page.getByRole('group',{name:'生成目标'}).getByRole('radio')).toHaveCount(2)
  await expect(page.getByText('综合推荐',{exact:true})).toHaveCount(0)
  await expect(goal(page,'single')).toBeChecked()
  await button(page,'生成候选通式').click()
  await checkSingle(page)
  await expect(selectedSingle(page)).toContainText('唯一还原 8 / 8')
  await expect(page.locator('.ds-more .ds-single').first()).toBeHidden()
  await expect(page.locator('.ds-more')).toBeVisible()
  await expect(page.locator('.v2-graph img')).toHaveAttribute('src',/monochrome=true/)
  await expect(page.locator('.v2-side').last()).toContainText('另有 1 条输入异常')
  await expect(button(page,'核对整套分组')).toHaveCount(0)
  await page.screenshot({path:info.outputPath('single.png')})
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await page.setViewportSize({width:1366,height:768})
  await button(page,'预览匹配结果').click()
  await expect(page.locator('.drawing-results')).toBeVisible()
  await button(page.getByRole('dialog',{name:'匹配结果预览'}),'关闭').click()
  await choosePartial(page)
  const selected=await selectedSingle(page).innerText()
  await button(page,'延长本批单一通式搜索').click()
  await expect(button(page,'返回常规搜索')).toBeVisible()
  await button(page,'返回常规搜索').click()
  await expect(selectedSingle(page)).toHaveAttribute('aria-pressed','true')
  await page.reload()
  await expect(goal(page,'single')).toBeChecked()
  await expect(selectedSingle(page)).toHaveAttribute('aria-pressed','true')
  await expect(selectedSingle(page)).toHaveText(selected,{useInnerText:true})
  await button(page,'查看延长搜索任务').click()
  await checkSingle(page)
  await goal(page,'series').check()
  await expect(button(page,'核对整套分组')).toBeVisible()
  await checkSeries(page,2)
  await expect(cards(page).first()).toHaveAttribute('aria-pressed','true')
  await goal(page,'single').check()
  await expect(selectedSingle(page)).toHaveAttribute('aria-pressed','true')
  expect((await check()).filter(j=>j.kind==='scaffolds')).toHaveLength(2)
})

test('分组按并集统计，比较当前组或跨组，返回原组后能继续查看',async({page},info)=>{
  const check=await prepare(page,info)
  await goal(page,'series').check()
  await button(page,'生成候选通式').click()
  await checkSeries(page,2)
  await expect(page.locator('.v2-side').last()).toContainText('整套已分配 8 条')
  await expect(page.getByRole('button',{name:/对比待处理/})).toHaveCount(0)
  await page.screenshot({path:info.outputPath('series-two.png')})
  await page.locator('.ds-groups button').nth(1).click()
  await expect(page.locator('.ds-select select')).toHaveCount(0)
  await expect(page.locator('.ds-group').nth(1)).toHaveAttribute('aria-pressed','true')
  await button(page,'收起左侧清单').click()
  await expect(page.locator('.ds-select select')).toHaveValue('1')
  await button(page,'展开左侧清单').click()
  await expect(page.locator('.ds-select select')).toHaveCount(0)
  await expect(page.locator('.ds-group img').last()).toHaveAttribute('src',/monochrome=true/)
  await button(page,'用这组分子对齐').click()
  await expect(tiles(page)).toHaveCount(3)
  await button(page,'返回原自动方案').click()
  await expect(page.locator('.ds-groups button').nth(1)).toHaveAttribute('aria-pressed','true')
  await page.getByLabel('比较范围',{exact:true}).selectOption('all')
  await button(page,'跨组对齐代表分子').click()
  await expect(tiles(page)).toHaveCount(4)
  await expect(tiles(page).nth(1)).toContainText('021')
  await button(page,'全自动生成').click()
  await expect(button(page,'核对整套分组')).toBeVisible()
  await expect(page.locator('.ds-groups button').nth(1)).toHaveAttribute('aria-pressed','true')
  await expect(page.getByLabel('比较范围',{exact:true})).toHaveValue('all')
  await check()
})

test('对照例外保留手选与基准锁，完整待处理清单与对齐数量分开',async({page},info)=>{
  const check=await prepare(page,info)
  await button(page,'从代表分子开始').click()
  await button(page,'查看分子 010').click()
  await button(page,'仅选当前').click()
  await button(page,'比较代表分子 · 1').click()
  await button(page,'选中环 1').click()
  await button(page,'全自动生成').click()
  await button(page,'生成候选通式').click()
  await choosePartial(page)
  const compare=page.getByRole('button',{name:/^对比待处理分子（\d+ 条）$/})
  await button(page,'未匹配 5').click()
  await expect(page.getByLabel('已有代表分子',{exact:true})).toHaveValue('new')
  await expect(page.locator('.ds-transfer')).not.toContainText(/优先带入|仅比较原分子|待处理共|对齐 \d+ 条/)
  await compare.click()
  await expect(tiles(page)).toHaveCount(6)
  await expect(page.locator('.rv-board')).toContainText('自动方案待处理 5 条 · 当前对齐 6 条')
  await expect(page.locator('.rv-board')).not.toContainText('090')
  await button(page,'返回原自动方案').click()
  await expect(selectedSingle(page)).toHaveAttribute('aria-pressed','true')
  await expect(button(page,'未匹配 5')).toHaveAttribute('aria-pressed','true')
  await button(page,'从代表分子开始').click()
  await expect(tiles(page)).toHaveCount(1)
  await expect(tiles(page).first()).toContainText('基准 · 010')
  await expect(page.locator('.rv-target[aria-pressed=true]')).toHaveCount(6)
  await button(page,'完全锁定选区').click()
  await button(page,'全自动生成').click()
  await expect(page.getByLabel('已有代表分子',{exact:true})).toBeDisabled()
  await compare.click()
  await expect(tiles(page).first()).toContainText('基准 · 010')
  await expect(page.locator('.rv-board')).toContainText('自动方案待处理 5 条 · 当前对齐 1 条')
  await expect(page.locator('.rv-pinned')).toContainText('完全锁定')
  await page.reload()
  await expect(button(page,'返回原自动方案')).toBeVisible()
  await button(page,'返回原自动方案').click()
  await button(page,'从代表分子开始').click()
  await expect(page.locator('.rv-pinned')).toContainText('完全锁定')
  await check()
})

test('仅一种有效结构时不发搜索任务',async({page},info)=>{
  const check=await prepare(page,info,'ID,SMILES\n1,CCC\n2,CCC\n3,bad\n')
  await goal(page,'single').check()
  await expect(page.locator('.ds-targets')).toContainText('仅一种有效结构')
  await expect(button(page,'生成候选通式')).toHaveCount(0)
  expect(await check()).toHaveLength(0)
})

test('一张初始通式能完整还原时只列一次，仍经整批预览确认',async({page},info)=>{
  const check=await prepare(page,info,source.split('\n').slice(0,4).join('\n'))
  await goal(page,'single').check()
  await button(page,'生成候选通式').click()
  await expect(page.locator('.ds-targets')).toContainText('初始通式已唯一还原全部有效输入')
  await expect(cards(page).filter({hasText:'初始方案'})).toHaveCount(1)
  await expect(cards(page).first()).toHaveAttribute('aria-pressed','true')
  await expect(cards(page).first()).toContainText('唯一还原 3 / 3')
  await expect(button(page,'核对整套分组')).toHaveCount(0)
  await button(page,'预览匹配结果').click()
  await expect(page.locator('.drawing-results')).toBeVisible()
  await check()
})

const mixedSeries='ID,SMILES\nA,CCO\nB,CCN\nC,c1ccccc1\nD,C1CCCCC1\n'
function trackRuns(page){
  const requests=[]
  page.on('request',r=>{
    if(r.method()==='POST'&&r.url().endsWith('/design-runs'))requests.push(r.postDataJSON())
  })
  return requests
}

test('首个母核已全覆盖仍给出不同切分，分组和单图分别记住选择并共享一次计算',async({page},info)=>{
  const check=await prepare(page,info,csvFile(compounds.complete).buffer.toString())
  const requests=trackRuns(page)
  await expect(goal(page,'single')).toBeChecked()
  await button(page,'生成候选通式').click()
  await checkSingle(page)
  await expect(selectedSingle(page)).toContainText('唯一还原 8 / 8')
  await expect(selectedSingle(page)).toContainText('初始方案')
  await page.screenshot({path:info.outputPath('single-initial.png')})
  await openAlternatives(page)
  await expect(cards(page).first()).toHaveAttribute('aria-pressed','true')
  await expect(cards(page).nth(1)).toContainText('唯一还原 8 / 8')
  await expect(cards(page).filter({hasText:'保留主系列'}).first()).toBeVisible()
  await page.screenshot({path:info.outputPath('single-cuts.png')})
  const selected=await cards(page).nth(1).innerText()
  await cards(page).nth(1).click()
  await expect(selectedSingle(page)).toHaveText(selected,{useInnerText:true})
  await goal(page,'series').check()
  await checkSeries(page,1)
  await expect(cards(page).first()).toHaveAttribute('aria-pressed','true')
  await expect(button(page,'核对整套分组')).toBeVisible()
  await page.reload()
  await expect(goal(page,'series')).toBeChecked()
  await goal(page,'single').check()
  await checkSingle(page)
  await expect(selectedSingle(page)).toHaveText(selected,{useInnerText:true})
  await expect(button(page,'预览匹配结果')).toBeVisible()
  expect(requests).toHaveLength(1)
  expect((await check()).filter(j=>j.kind==='scaffolds')).toHaveLength(1)
})

test('未完整匹配才继续单图搜索，合并重复候选，切到分组可核对和取消',async({page},info)=>{
  const check=await prepare(page,info,mixedSeries)
  const requests=trackRuns(page)
  await button(page,'生成候选通式').click()
  await expect(button(page,'延长本批单一通式搜索')).toBeVisible({timeout:30000})
  expect(requests.map(r=>r.goal)).toEqual(['balanced','single'])
  expect(requests.every(r=>r.intensity==='standard'&&r.expected_head===null)).toBe(true)
  await expect(page.locator('.ds-targets')).toContainText('单图只覆盖部分输入。切到「系列分组」可整套核对，已分配 4 / 4 条。')
  await checkSingle(page)
  await expect(cards(page)).toHaveCount(3)
  await expect(cards(page).first()).toHaveAttribute('aria-pressed','true')
  await goal(page,'series').check()
  await expect(goal(page,'series')).toBeChecked()
  await checkSeries(page,3)
  await page.screenshot({path:info.outputPath('series-groups.png')})
  await button(page,'核对整套分组').click()
  const modal=page.getByRole('dialog',{name:'核对整套分组'})
  await expect(modal).toContainText('全部 3 组')
  await button(modal,'关闭').click()
  await page.reload()
  await expect(goal(page,'series')).toBeChecked()
  await goal(page,'single').check()
  await checkSingle(page)
  await expect(cards(page)).toHaveCount(3)
  expect(requests).toHaveLength(2)
  await check()
})

test('分组优先不主动追加单图搜索，切换、刷新和历史选择不会重复发任务',async({page},info)=>{
  const check=await prepare(page,info,mixedSeries)
  const requests=trackRuns(page)
  await goal(page,'series').check()
  await button(page,'生成候选通式').click()
  await expect(button(page,'核对整套分组')).toBeVisible()
  await goal(page,'single').check()
  await expect(button(page,'继续寻找单一通式')).toBeVisible()
  await page.reload()
  await expect(button(page,'继续寻找单一通式')).toBeVisible()
  expect(requests).toHaveLength(1)
  await button(page,'继续寻找单一通式').click()
  await expect(button(page,'延长本批单一通式搜索')).toBeVisible()
  expect(requests).toHaveLength(2)
  await check()
})

test('旧版综合选择和归属过滤可恢复为单一通式目标，不替换原有候选',async({page},info)=>{
  const check=await prepare(page,info)
  const requests=trackRuns(page)
  await button(page,'生成候选通式').click()
  await choosePartial(page)
  await button(page,'未匹配 5').click()
  const selected=await selectedSingle(page).innerText()
  // Start from series so writing the wrong legacy target key cannot pass by default.
  await goal(page,'series').check()
  await page.evaluate(()=>{
    const key=Object.keys(sessionStorage).find(k=>k.startsWith('["design-choice",'))
    const [,root,actor,batch,,job]=JSON.parse(key)
    const target=JSON.stringify(['design-target',actor,root.split('/').pop(),batch])
    if(sessionStorage.getItem(target)!=='series')throw new Error('本批目标未按账号和项目保存')
    sessionStorage.setItem(JSON.stringify(['design-choice',root,actor,batch,'balanced',job]),sessionStorage.getItem(key))
    sessionStorage.removeItem(key)
    sessionStorage.setItem(target,'balanced')
  })
  await page.reload()
  await expect(goal(page,'single')).toBeChecked()
  await expect(selectedSingle(page)).toHaveAttribute('aria-pressed','true')
  await expect(selectedSingle(page)).toHaveText(selected,{useInnerText:true})
  await expect(button(page,'未匹配 5')).toHaveAttribute('aria-pressed','true')
  expect(requests).toHaveLength(1)
  await check()
})

test('重算首选仅继承同代明确手选，筛选和旧算法不锁定候选', async ({ page }, info) => {
  const check = await prepare(page, info, mixedSeries)
  await goal(page, 'series').check()
  await button(page, '生成候选通式').click()
  await expect(button(page, '核对整套分组')).toBeVisible()
  await goal(page, 'single').check()
  await checkSingle(page)
  const selected = selectedSingle(page)
  const first = await selected.locator('b').innerText()
  const filter = page.locator('.ds-counts button').first()
  await expect(filter).toBeVisible()
  await filter.click()
  await page.reload()
  await expect(selected.locator('b')).toHaveText(first)
  await expect(filter).toHaveAttribute('aria-pressed', 'true')

  // Keep both synthetic candidates and their IDs, but promote the other one in a later run.
  let second = true
  let legacy = false
  let initial = false
  let changedDomain = false
  await page.route('**/workspace', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    const shared = data.design
    if (initial) {
      const { candidates, shelf } = shared.result
      const group = candidates[0].groups[0]
      shared.result.candidates = [
        {
          groups: [{ ...group, core: 'Fc1cc[c:1]([*:8])cc1', x_sites: 1, atom_choices: { X1: ['C', 'N'] } }],
        },
      ]
      shelf.existing = { ...shelf.options[0], rank: [4] }
    }
    if (second) {
      const single = structuredClone(shared)
      single.id += changedDomain ? '-changed' : '-single'
      single.result.design.goal = 'single'
      if (changedDomain) single.result.candidates[0].groups[0].atom_choices.X1 = ['C']
      const next = single.result.shelf.options.find((item) => item.name !== first)
      next.rank = [0, -4, -4, -4]
      next.name = '重算首选'
      data.design_runs.single = single
    }
    if (legacy) {
      shared.legacy = true
      shared.result.design.algorithm -= 1
    }
    await route.fulfill({ response, json: data })
  })
  await page.reload()
  await expect.soft(selected.locator('b'), '筛选不锁定首选').toHaveText('重算首选', { timeout: 5000 })
  second = false
  await page.reload()
  await expect(selected.locator('b')).toHaveText(first)
  await selected.click()
  await filter.click()
  second = true
  await page.reload()
  await expect(selected.locator('b')).toHaveText(first)
  await expect(filter).toHaveAttribute('aria-pressed', 'true')
  legacy = true
  second = false
  await page.reload()
  await expect(button(page, '按新版规则重新核对')).toBeVisible()
  await expect(selected.locator('b')).toHaveText(first)
  second = true
  await page.reload()
  await expect.soft(selected.locator('b'), '旧任务不覆盖重算首选').toHaveText('重算首选', { timeout: 5000 })
  await page.screenshot({ path: info.outputPath('recalculated.png') })

  // Empty initial IDs need a matching structure and X domain even within one algorithm.
  legacy = false
  second = false
  initial = true
  await page.reload()
  await openAlternatives(page)
  await cards(page).filter({ hasText: '初始方案' }).click()
  second = true
  await page.reload()
  await expect(selected).toContainText('初始方案')
  changedDomain = true
  await page.reload()
  await expect(selected.locator('b')).toHaveText('重算首选', { timeout: 5000 })
  await check()
})

test('历史单图和分组首稿各自核对，补充切分后仍用原任务采用分组',async({page},info)=>{
  const previous={}
  const check=await prepare(page,info,csvFile(compounds.complete).buffer.toString(),async root=>{
    const {batch}=await (await page.request.get(root+'/workspace')).json()
    for(const goal of ['single','series']){
      const response=await page.request.post(root+'/batches/'+batch.id+'/design-runs',{
        headers:{'X-Markush-Request':'1'},data:{goal,expected_head:null},
      })
      expect(response.ok()).toBe(true)
      const {job_id}=await response.json()
      previous[goal]=job_id
      await waitJob(page,root,job_id)
    }
  })
  const runs=trackRuns(page)
  await expect(goal(page,'single')).toBeChecked()
  await expect(cards(page)).toHaveCount(1)
  await expect(button(page,'补充比较其他切分')).toBeVisible()
  await goal(page,'series').check()
  await expect(button(page,'核对整套分组')).toBeVisible()
  await goal(page,'single').check()
  expect(runs).toHaveLength(0)
  await button(page,'补充比较其他切分').click()
  await openAlternatives(page)
  await expect(cards(page).nth(1)).toContainText('唯一还原 8 / 8')
  await expect(cards(page).first()).toHaveAttribute('aria-pressed','true')
  await goal(page,'series').check()
  await checkSeries(page,1)
  expect(runs).toHaveLength(1)
  await button(page,'核对整套分组').click()
  await check()
  const result=page.waitForResponse(r=>r.url().endsWith('/design-runs/adopt'))
  await button(page,'创建基础稿').click()
  const saved=await result
  expect(saved.ok()).toBe(true)
  expect(saved.request().postDataJSON()).toEqual({job_id:previous.series,goal:'series',confirmed:true})
  await expect(page.getByRole('table',{name:'取代基结构矩阵'})).toBeVisible()
})

test('146 条独立合成输入自动比较，切换到整套分组不另起任务',async({page},info)=>{
  test.setTimeout(150000)
  const check=await prepare(page,info,csvFile(compounds.long).buffer.toString())
  const requests=trackRuns(page)
  const start=Date.now()
  await button(page,'生成候选通式').click()
  await expect(cards(page).first()).toContainText(/146 \/ 146/,{timeout:105000})
  await expect(page.locator('.ds-targets [role="status"]')).toContainText(/初始分组已是|全部有效输入|本轮|存在多种归属|达到搜索上限/,{timeout:60000})
  const count=requests.length
  await checkSingle(page)
  const candidates=await cards(page).count()
  await page.screenshot({path:info.outputPath('automatic-146.png')})
  await goal(page,'series').check()
  await checkSeries(page,1)
  await expect(cards(page).first()).toContainText('式（I-1） · 146 条')
  await expect(button(page,'核对整套分组')).toBeVisible()
  expect(requests).toHaveLength(count)
  const jobs=await check()
  expect(jobs.filter(j=>j.kind==='scaffolds')).toHaveLength(count)
  console.log('146 synthetic / auto comparison, ms',Date.now()-start,'runs',count,'cards',candidates)
})

test('单图无可用候选时不拿第一组替代，旧版分组选择也不混入单图',async({page},info)=>{
  const check=await prepare(page,info)
  const requests=trackRuns(page)
  await goal(page,'series').check()
  await button(page,'生成候选通式').click()
  await checkSeries(page,2)
  await page.locator('.ds-group').last().click()
  // Simulate the prior UI, which allowed selecting a single cut in the series tab.
  await page.evaluate(()=>{
    const key=Object.keys(sessionStorage).find(k=>k.startsWith('["design-choice",'))
    const saved=JSON.parse(sessionStorage.getItem(key))
    sessionStorage.setItem(key,JSON.stringify({...saved,option:'previous-cut'}))
  })
  await page.reload()
  await checkSeries(page,2)
  await expect(page.locator('.ds-group').last()).toHaveAttribute('aria-pressed','true')
  await goal(page,'single').check()
  await checkSingle(page)
  await openAlternatives(page)
  const cut=await page.locator('.ds-more .ds-single').first().innerText()
  await page.locator('.ds-more .ds-single').first().click()
  const saved=await selectedSingle(page).innerText()
  expect(saved).toBe(cut)
  // Empty results are a valid server outcome even when groups exist.
  await page.route('**/workspace',async route=>{
    const response=await route.fetch()
    const data=await response.json()
    data.design.result.shelf={...data.design.result.shelf,status:'no_candidate',options:[]}
    await route.fulfill({response,json:data})
  },{times:1})
  await page.reload()
  await expect(page.locator('.ds-list')).toContainText('暂无单一通式候选')
  await expect(cards(page)).toHaveCount(0)
  await expect(page.locator('.v2-structure h3')).toContainText('原始分子')
  await expect(button(page,'预览匹配结果')).toHaveCount(0)
  await expect(button(page,'编辑候选通式')).toHaveCount(0)
  await expect(button(page,'继续寻找单一通式')).toBeVisible()
  await goal(page,'series').check()
  await checkSeries(page,2)
  await expect(page.locator('.ds-group').last()).toHaveAttribute('aria-pressed','true')
  await goal(page,'single').check()
  await page.reload()
  await checkSingle(page)
  await expect(selectedSingle(page)).toHaveText(saved,{useInnerText:true})
  expect(requests).toHaveLength(1)
  await check()
})


test('已有还原证据但拆分位置尚未核完时，不提示用户选择不存在的拆分',async({page},info)=>{
  const check=await prepare(page,info)
  await button(page,'生成候选通式').click()
  await checkSingle(page)
  // Reproduce a bounded search with a verified forward assignment and no inverse solution yet.
  await page.route('**/workspace',async route=>{
    const response=await route.fetch()
    const data=await response.json()
    for(const task of [data.design,...Object.values(data.designs||{})]){
      const shelf=task?.result?.shelf
      if(!shelf?.options?.length)continue
      const item=shelf.options[0]
      const verified=data.batch.records.filter(row=>!row.problems.length).map(row=>row.id)
      const unresolved=verified.map(id=>({id,code:'ownership_pending',reason:'拆分位置待核实'}))
      Object.assign(shelf,{status:'ambiguous',options:[{...item,verified,matched:[],equivalent:[],ambiguous:[],unresolved}]})
    }
    await route.fulfill({response,json:data})
  })
  await page.reload()
  await expect(selectedSingle(page)).toContainText('可还原 8 / 8')
  await expect(selectedSingle(page)).toContainText('拆分位置未核完 8')
  await expect(selectedSingle(page)).not.toContainText('待选拆分')
  await expect(page.locator('.ds-targets')).toContainText('拆分位置尚未核完')
  await expect(page.locator('.ds-targets')).not.toContainText('请确认拆分方式')
  await check()
})

test('整批回拼证据优先，等价位点折叠后只核对真正的分歧',async({page},info)=>{
  test.setTimeout(240000)
  const csv=readFileSync(new URL('../../datasets/example_66.csv',import.meta.url),'utf8')
  const check=await prepare(page,info,csv)
  const runs=trackRuns(page)
  await button(page,'生成候选通式').click()
  await expect(selectedSingle(page)).toContainText('自动确定归属 64 / 66',{timeout:170000})
  await expect(selectedSingle(page)).toContainText('可还原 66 / 66（含待选拆分）')
  await expect(selectedSingle(page)).toContainText('待选拆分方式 2')
  await expect(selectedSingle(page)).not.toContainText('未匹配')
  await expect(page.locator('.ds-issues')).toContainText('33、34')
  await expect(page.locator('.ds-groups')).toHaveCount(0)
  await page.screenshot({path:info.outputPath('single-reviewed.png')})
  await page.reload()
  await expect(selectedSingle(page)).toContainText('自动确定归属 64 / 66')
  expect(runs.map(r=>r.goal)).toEqual(['balanced','single'])
  await button(page,'预览匹配结果').click()
  const result=page.locator('.drawing-results')
  await expect(result).toContainText('自动匹配 64 条',{timeout:45000})
  await expect(result).toContainText('待选拆分方式 2 条')
  await check()
})


test('单图只能覆盖部分输入时，列出整套分组的有效编号并集',async({page},info)=>{
  const check=await prepare(page,info)
  await button(page,'生成候选通式').click()
  await checkSingle(page)
  await page.route('**/workspace',async route=>{
    const response=await route.fetch()
    const data=await response.json()
    const ids=data.batch.records.filter(row=>!row.problems.length).map(row=>row.id)
    for(const task of [data.design,...Object.values(data.design_runs||{})]){
      const shelf=task?.result?.shelf
      if(!shelf?.options?.length)continue
      const item=shelf.options[0]
      const matched=ids.slice(0,1)
      const unresolved=ids.slice(1).map(id=>({id,code:'template_mismatch',reason:'未匹配'}))
      Object.assign(shelf,{status:'partial',options:[{...item,verified:matched,matched,
        rank:[2,-1,-1],equivalent:[],ambiguous:[],unresolved}]})
    }
    await route.fulfill({response,json:data})
  })
  await page.reload()
  await expect(page.locator('.ds-targets')).toContainText('已分配 8 / 8 条')
  await goal(page,'series').check()
  await expect(button(page,'核对整套分组')).toBeVisible()
  await expect(page.locator('.v2-side').last()).toContainText('整套已分配 8 条')
  await check()
})

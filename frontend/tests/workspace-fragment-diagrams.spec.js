import {test,expect} from '@playwright/test'
import {evidence} from './fixtures/fragment-evidence.js'
import {writeFile} from 'node:fs/promises'
import {beginProvided,recognizeFormula} from './fixtures/workspace-import.js'
import {openSavedDraft} from './fixtures/saved-draft.js'
import {createProject,downloadWord} from './fixtures/project.js'

const btn=(at,name)=>at.getByRole('button',{name,exact:true})
const panelOf=page=>page.getByRole('region',{name:'按完整片段选择'})
const sorted=values=>[...values].sort((a,b)=>a-b)
const pairs=cut=>cut.bonds.map(b=>b.bond)
const apply=panel=>panel.getByRole('button',{name:/^(应用|选择)此切口/})
const shoot=async(page,info,file)=>{
  await page.evaluate(()=>Promise.all([...document.querySelectorAll('.fc-panel img')].map(i=>i.decode())))
  await page.screenshot({path:info.outputPath(file+'.png')})
}
test.use({actionTimeout:20000,video:process.env.MARKUSH_RECORD==='1'?{mode:'on',size:{width:1440,height:960}}:'off'})
test.beforeEach(async({page})=>{
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/,route=>route.abort())
  await page.route('**/demo*',route=>route.abort())
})
async function open(page,info,core,values,auto=false){
  const csv=['ID,SMILES',...values.map((v,i)=>String(i+1).padStart(3,'0')+','+v)].join('\n')
  const {root,head,issues}=await beginProvided(page,info,csv)
  await expect(page.getByText(/试用案例|合成示例|载入示例/)).toHaveCount(0)
  await recognizeFormula(page,core)
  const loaded=page.waitForResponse(r=>r.url().endsWith('/drawing/fragment-choices'),{timeout:60000})
  await btn(page,'预览匹配结果').click()
  if(!auto)await btn(page,'全部工具').click()
  const panel=panelOf(page)
  if(auto)await btn(panel,'按完整片段选择').click()
  const response=await loaded
  expect(response.ok()).toBeTruthy()
  const book=await response.json()
  expect(await head()).toBeNull()
  return {root,head,issues,panel,book}
}

async function chooseBySource(panel,book,expected){
  const id=await panel.locator('.fc-thumb[aria-current=true]').getAttribute('data-id')
  const gallery=book.gallery.find(f=>f.id===id)
  const row=gallery.rows[0]
  const item=book.fragments.find(f=>f.id===id)
  const actual=cut=>cut.segments.map(s=>sorted(s.atoms.map(i=>row.atom_map[i])))
  const matches=item.cuts.filter(c=>JSON.stringify(actual(c))===JSON.stringify(expected))
  expect(matches).toHaveLength(1)
  const cut=matches[0]
  const src=await panel.locator('.fc-whole img').getAttribute('src')
  for(const bond of pairs(cut)){
    const key=panel.locator('.fc-bond[data-bond="'+bond+'"]')
    await expect(key).toHaveText(String(bond+1))
    await key.click()
    await expect(key).toHaveAttribute('aria-pressed','true')
    await expect(panel.locator('.fc-whole img')).toHaveAttribute('src',src)
  }
  const selected=panel.locator('.fc-parts').first().locator('[data-site]')
  await expect(selected).toHaveCount(expected.length)
  for(const [i,segment] of cut.segments.entries()){
    const cell=selected.nth(i)
    await expect(cell).toHaveAttribute('data-site',item.sites[i])
    const atoms=(await cell.getAttribute('data-atoms')).split(',').filter(Boolean).map(Number)
    expect(sorted(atoms.map(a=>row.atom_map[a]))).toEqual(expected[i])
    await expect(cell.locator('img')).toBeVisible()
    const mask=panel.locator('.fc-whole g[data-site="'+segment.site+'"] circle')
    const indices=await mask.evaluateAll(nodes=>nodes.map(n=>Number(n.dataset.atom)))
    expect(sorted(indices.map(a=>row.atom_map[a]))).toEqual(expected[i])
  }
  await expect(apply(panel)).toBeEnabled()
  return {item,cut,gallery}
}

async function saveAndReopen(page,info,context,count,decisions,file){
  const {root,issues,head}=context
  const checked=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'))
  await btn(page,'核验并查看保存影响').click()
  const result=await checked
  expect(result.ok()).toBeTruthy()
  const body=result.request().postDataJSON()
  expect(body.fragment_picks.map(p=>p.cut)).toEqual(decisions)
  expect((await result.json()).strict.drawing_summary.verified).toBe(count)
  expect(await head()).toBeNull()
  const applied=page.waitForResponse(r=>r.url().endsWith('/drawing/apply'))
  await btn(page.getByRole('dialog',{name:'批量提取取代基'}),'建稿并核对取代基').click()
  const revision=(await (await applied).json()).revision_id
  await expect(page.locator('.ws-table')).toBeVisible({timeout:30000})
  const checkSaved=async(suffix)=>{
    const evidence=[]
    await btn(page,'查看完整片段与切口').click()
    const dialog=page.getByRole('dialog',{name:'已保存的完整片段与切口'})
    await expect(dialog.locator('.fc-whole img')).toBeVisible({timeout:30000})
    for(const p of body.fragment_picks){
      const target=context.book.fragments.find(f=>f.id===p.fragment)
      const cut=target.cuts.find(c=>c.id===p.cut)
      await dialog.locator('.fc-thumb[data-id$="'+p.fragment+'"]>button').click()
      await expect(dialog.locator('.fc-parts [data-site]')).toHaveCount(cut.segments.length)
      await expect(dialog.locator('.fc-compare img')).toBeVisible()
      await expect(dialog.locator('.fc-compare .ws-overlay circle').first()).toBeVisible()
      expect(await dialog.locator('.fc-bond').evaluateAll(els=>els.map(el=>Number(el.dataset.bond)))).toEqual(pairs(cut))
      await expect(dialog.locator('.fc-bond')).toHaveText(pairs(cut).map(n=>String(n+1)))
      const group=context.book.gallery.find(f=>f.id===p.fragment)
      for(const s of cut.segments)await expect(dialog.locator('.fc-parts [data-site="'+s.site+'"]')).toHaveAttribute('data-atoms',s.atoms.join(','))
      for(const id of p.ids){
        const row=group.rows.find(r=>r.id===id)
        await dialog.locator('.fc-title select').selectOption(id)
        await expect(dialog.getByAltText('原分子 '+id)).toBeVisible()
        const overlay=dialog.locator('.fc-compare .ws-overlay g')
        await expect(overlay).toHaveCount(cut.segments.length+1)
        const expected=[...cut.segments.map(s=>s.atoms.map(a=>row.atom_map[a])),row.ports.map(p=>p.anchor)]
        for(const [i,indices] of expected.entries()){
          const actual=await overlay.nth(i).locator('circle').evaluateAll(nodes=>nodes.map(n=>Number(n.dataset.atom)))
          expect(sorted(actual)).toEqual(sorted(indices))
          evidence.push({id,site:cut.segments[i]?.site||'连接端',atoms:sorted(actual),
            value:cut.segments[i]?.value,cut:cut.id,bonds:pairs(cut).map(b=>row.bond_map[b])})
        }
      }
    }
    await writeFile(info.outputPath(file+'-'+suffix+'.json'),JSON.stringify(evidence))
    await shoot(page,info,file+'-'+suffix)
    await btn(dialog,'关闭').click()
    expect(await head()).toBe(revision)
  }
  const review=await (await page.request.get(root+'/revisions/'+revision+'/workspace/variables')).json()
  await writeFile(info.outputPath(file+'-review.json'),JSON.stringify(review))
  const items=review.fragment_sets
  expect(items.flatMap(f=>f.plans.flatMap(p=>p.sources))).toHaveLength(count)
  await evidence(page,info,file+'-review-matrix',page,items.filter(f=>f.plans.some(p=>p.sources.some(s=>s.id==='001'))))
  await checkSaved('matrix')
  await btn(page,'取代基汇总与去重').click()
  await evidence(page,info,file+'-review-summary',page,items)
  await checkSaved('summary')
  await page.reload()
  expect(await head()).toBe(revision)
  const saved=await (await page.request.get(root+'/revisions/'+revision+'/drawing-fragments')).json()
  expect(saved.assigned).toBe(count)
  const fragments=saved.formulas.flatMap(f=>f.groups.flatMap(g=>g.fragments))
  for(const p of body.fragment_picks){
    const found=fragments.find(f=>f.id===p.fragment)
    expect(found.sources.map(r=>r.id).sort()).toEqual([...p.ids].sort())
    expect(found.structure).toBe(context.book.fragments.find(f=>f.id===p.fragment).structure)
  }
  await openSavedDraft(page)
  await expect(page.locator('.wd-coverage')).toContainText(count+' / '+count)
  await page.screenshot({path:info.outputPath(file+'-reopened.png')})
  await evidence(page,info,file+'-review-preview',page.locator('.wd-paper'),items)
  await checkSaved('export')
  const word=await downloadWord(page,page.getByRole('link',{name:'导出待核对稿 Word'}))
  await word.saveAs(info.outputPath(file+'.docx'))
  expect(issues).toEqual([])
}

test('正式导入三段片段 · 杂环、羰基支链和短值',async({page},info)=>{
  test.setTimeout(150000)
  const data=['Fc1cc(CCc2ncccc2)ccc1Cl','Fc1cc(CCc2ncccc2)ccc1Br','Fc1cc(CCC(=O)N)ccc1Cl','Fc1cc(CO)ccc1Br']
  const context=await open(page,info,'Fc1cc([*:13][*:3][*:8])ccc1[*:6]',data)
  const {panel,book}=context
  await expect(panel.locator('.fc-thumb img')).toHaveCount(3)
  await expect(panel.locator('.fc-whole img')).toBeInViewport()
  await shoot(page,info,'three-initial')
  const first=panel.locator('.fc-whole img')
  const before=await first.getAttribute('src')
  await panel.locator('.fc-plan').and(panel.getByRole('button',{name:/R3 单键直连/})).click()
  await expect(panel.locator('.fc-parts [data-site="R3"] img')).toBeVisible()
  await expect(first).toHaveAttribute('src',before)
  await shoot(page,info,'three-direct')
  await btn(page,'定位 R13').click()
  await expect(panel.getByAltText('原分子 001')).toBeVisible()
  await expect(page.locator('.fc-formula [aria-pressed=true]')).toHaveCount(3)
  await btn(panel,'放大R13—R3—R8 完整片段').click()
  const stage=panel.locator('.fc-whole .fc-stage')
  const box=await stage.boundingBox()
  await page.mouse.move(box.x+31,box.y+35)
  await page.mouse.down()
  await page.mouse.move(box.x+62,box.y+50,{steps:6})
  await page.mouse.up()
  await expect(stage.locator('.fc-frame')).not.toHaveCSS('transform','matrix(1.5, 0, 0, 1.5, 0, 0)')
  await btn(panel,'复位R13—R3—R8 完整片段').click()
  const expected=[[[4],[5],[6,7,8,9,10,11]],[[4],[5,6,7],[8]],[[4],[],[5]]]
  const decisions=[]
  for(const [i,atoms] of expected.entries()){
    const {cut}=await chooseBySource(panel,book,atoms)
    decisions.push(cut.id)
    await shoot(page,info,'three-cut-'+i)
    await apply(panel).click()
    await expect(panel).toContainText('已选 '+(i+1)+' 种')
    if(!i){
      await btn(panel,'撤销上次片段选择').click()
      await expect(panel.locator('.fc-thumb')).toHaveCount(3)
      await btn(panel,'重做片段选择').click()
    }
  }
  await saveAndReopen(page,info,context,4,decisions,'three')
})

test('正式导入四段片段 · 连点三键、暂存恢复与逐条回读',async({page},info)=>{
  test.setTimeout(150000)
  const context=await open(page,info,'F[*:9][*:3][*:8][*:11]',['FCCCOC','FCCCOC(=O)N'])
  const {panel,book,head}=context
  await expect(panel.locator('.fc-thumb img')).toHaveCount(2)
  await shoot(page,info,'four-initial')
  const {cut}=await chooseBySource(panel,book,[[1],[2],[3],[4,5]])
  await shoot(page,info,'four-selected')
  const picture=await panel.locator('.fc-whole img').getAttribute('src')
  await apply(panel).click()
  await btn(page,'暂存并退出').click()
  await expect(panel).toHaveCount(0)
  await page.reload()
  await page.getByRole('button',{name:/^继续核对暂存的拆分/}).click()
  await expect(panel).toContainText('已填入 1 条')
  await panel.getByRole('button',{name:/查看已完成/}).click()
  await expect(panel.locator('.fc-whole img')).toHaveAttribute('src',picture)
  expect(await panel.locator('.fc-bond[aria-pressed=true]').evaluateAll(els=>els.map(el=>Number(el.dataset.bond)))).toEqual(pairs(cut))
  await shoot(page,info,'four-resumed')
  expect(await head()).toBeNull()
  await panel.getByRole('button',{name:/返回待处理/}).click()
  const second=await chooseBySource(panel,book,[[1],[2],[3,4],[5,6,7]])
  await apply(panel).click()
  await saveAndReopen(page,info,context,2,[cut.id,second.cut.id],'four')
})

test('连续重试共用在途请求，迟到的结构图不改变当前切口',async({page},info)=>{
  let attempts=0,release
  const gate=new Promise(resolve=>{release=resolve})
  await page.route('**/api/structure/cut-map',async route=>{
    const {smiles,mode}=route.request().postDataJSON()
    if(mode==='fragment'&&smiles==='C[*:1]'){
      if(++attempts===1)return route.fulfill({status:503,json:{detail:'绘图中断'}})
      await gate
    }
    await route.continue()
  })
  try{
    const {panel,head,issues}=await open(page,info,'F[*:1][*:2]',['FC','FCCC#N'])
    const whole=panel.locator('.fc-whole')
    const retry=btn(whole,'重试绘图')
    await expect(retry).toBeVisible()
    await retry.evaluate(el=>{el.click();el.click()})
    await expect.poll(()=>attempts).toBe(2)
    await panel.getByRole('button',{name:/示例 002$/}).click()
    await expect(whole.locator('img')).toBeVisible()
    const plan=panel.locator('.fc-plan').last()
    await plan.click()
    await expect(plan).toHaveAttribute('aria-pressed','true')
    const selected=await plan.getAttribute('data-plan')
    const src=await whole.locator('img').getAttribute('src')
    release()
    await expect(panel.locator('.fc-thumb img')).toHaveCount(2)
    await expect(whole.locator('img')).toHaveAttribute('src',src)
    await expect(panel.locator('.fc-plan[aria-pressed=true]')).toHaveAttribute('data-plan',selected)
    await expect(panel.locator('.fc-thumb[aria-current=true]>button')).toHaveAccessibleName(/示例 002$/)
    expect(attempts).toBe(2)
    expect(await head()).toBeNull()
    expect(issues).toEqual([])
  }finally{release()}
})

test('绘图失败保留待核对、对照原分子并重试，真实氢和直接键各有图',async({page},info)=>{
  let fail=true
  const retries=[]
  await page.route('**/api/structure/cut-map',async route=>{
    const {smiles,mode}=route.request().postDataJSON()
    if(mode==='fragment'&&smiles==='C[*:1]'){
      retries.push(fail?'503':'重试')
      if(fail)return route.fulfill({status:503,json:{detail:'绘图中断'}})
    }
    return route.continue()
  })
  const {panel,head,issues}=await open(page,info,'F[*:1][*:2]',['FC','FCCC#N'])
  const whole=panel.locator('.fc-whole')
  await expect(whole).toContainText('绘图失败，待核对')
  await expect(apply(panel)).toBeDisabled()
  await btn(whole,'查看原分子').click()
  await expect(panel.getByAltText('原分子 001')).toBeVisible()
  await shoot(page,info,'error-manual')
  fail=false
  await btn(whole,'重试绘图').click()
  await expect(whole.locator('img')).toBeVisible()
  const listRetry=panel.locator('.fc-thumb').getByRole('button',{name:'重试绘图'})
  if(await listRetry.count())await listRetry.click()
  await expect(panel.locator('.fc-thumb img')).toHaveCount(2)
  expect(retries).toContain('503')
  expect(retries).toContain('重试')
  await expect(panel.locator('.fc-parts [data-site="R2"]')).toContainText('氢')
  await shoot(page,info,'hydrogen-retry')
  await whole.locator('.fc-bond').click()
  await expect(panel.locator('.fc-parts [data-site="R1"]')).toContainText('单键直连')
  await expect(panel.locator('.fc-parts img')).toHaveCount(2)
  await expect(apply(panel)).toBeEnabled()
  await shoot(page,info,'direct-retry')
  expect(await head()).toBeNull()
  await writeFile(info.outputPath('retry.json'),JSON.stringify({retries,manual:true,head:await head()}))
  expect(issues).toEqual([])
})

for(const [name,core,values,ringCount] of [
  ['同原子共同成环','NC([*:4])([*:5])C#N',['NC(C)C#N','NC(C)(CC)C#N','NC1(CC1)C#N','NC1(CCC1)C#N'],2],
  ['相邻共同成环','NC([*:6])C([*:7])C#N',['NC1C(C#N)CCO1','NC1C(C#N)OCC1','NC1C(C#N)CCC1'],3],
]){
  test('自动确定收起 · '+name,async({page},info)=>{
    const {panel,book,head,issues}=await open(page,info,core,values,true)
    expect(book.gallery.filter(f=>f.ring)).toHaveLength(ringCount)
    await expect(panel.locator('.fc-thumb')).toHaveCount(0)
    await panel.getByRole('button',{name:/查看已完成/}).click()
    await expect(panel.locator('.fc-thumb img')).toHaveCount(book.gallery.length)
    for(const f of book.gallery.filter(f=>f.ring)){
      await panel.locator('.fc-thumb[data-id="'+f.id+'"]>button').click()
      await expect(panel).toContainText('无需切开环内键')
      await expect(panel.locator('.fc-whole img')).toBeVisible()
      await expect(panel.locator('.fc-bond')).toHaveCount(0)
      await panel.getByRole('button',{name:/对照原分子/}).click()
      const anchors=panel.locator('.fc-compare .ws-overlay g').last().locator('circle')
      await expect(anchors).toHaveCount(new Set(f.rows[0].ports.map(p=>p.anchor)).size)
    }
    await shoot(page,info,'ring-'+ringCount)
    expect(await head()).toBeNull()
    expect(issues).toEqual([])
  })
}

test('双端方向、双键构型、已确认片段的返回改选',async({page},info)=>{
  const {panel,book,head,issues}=await open(page,info,'F[*:7][*:4]Cl',['FCCOCl','FC/C=C/COCl','FC/C=C\\COCl'])
  await expect(panel.locator('.fc-thumb img')).toHaveCount(3)
  const {gallery}=await chooseBySource(panel,book,[[2,3],[1]])
  expect(gallery.sites).toEqual(['R4','R7'])
  expect(gallery.rows[0].ports.map(p=>p.anchor)).toEqual([4,0])
  await apply(panel).click()
  await panel.getByRole('button',{name:/查看已完成/}).click()
  await btn(panel,'重新选择此片段的切口').click()
  await chooseBySource(panel,book,[[3],[1,2]])
  await apply(panel).click()
  await expect(panel).toContainText('已填入 1 条')
  await chooseBySource(panel,book,[[4,5],[1,2,3]])
  await shoot(page,info,'two-ends')
  await apply(panel).click()
  await chooseBySource(panel,book,[[4,5],[1,2,3]])
  await apply(panel).click()
  await expect(panel).toContainText('已选 3 种 · 已填入 3 条')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('长列表随滚动显示新图，已落选项不占用决策',async({page},info)=>{
  const inputs=Array.from({length:26},(_,i)=>'Fc1cc(CCO)ccc1'+'C'.repeat(i+1))
  const {panel,book,head,issues}=await open(page,info,'Fc1cc([*:1][*:2])ccc1[*:3]',inputs)
  expect(book.fragments).toHaveLength(1)
  await expect(panel.locator('.fc-thumb img')).toHaveCount(1)
  await panel.getByRole('button',{name:/查看已完成/}).click()
  await expect(panel.locator('.fc-thumb')).toHaveCount(20)
  await panel.locator('.fc-rail').evaluate(el=>{el.scrollTop=el.scrollHeight})
  await expect(panel.locator('.fc-thumb img')).toHaveCount(26)
  await panel.locator('.fc-thumb>button').last().click()
  await expect(panel.locator('.fc-whole img')).toBeVisible()
  await expect(panel.locator('.fc-title')).toContainText('026')
  await expect(apply(panel)).toHaveCount(0)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})


for(const redo of [false,true])test('覆盖暂存可看清同键的不同归属 · '+(redo?'重做':'选择'),async({page},info)=>{
  const {panel,book,head}=await open(page,info,'F[*:8]([*:23])[*:25]',['FC(O)N','FC(N)O','FC(N)S'])
  const [a,b]=book.fragments[0].cuts
  expect(pairs(a)).toEqual(pairs(b))
  async function keep(cut){
    await panel.locator('.fc-plan[data-plan="'+cut.id+'"]').click()
    await apply(panel).click()
    await expect(panel).toContainText('已填入 2 条')
    if(redo)await btn(panel,'撤销上次片段选择').click()
    await btn(page,'暂存并退出').click()
  }
  const saved=page.waitForResponse(r=>r.url().endsWith('/drawing/draft')&&r.request().method()==='POST')
  await keep(a)
  expect((await saved).ok()).toBeTruthy()
  await expect(panel).toHaveCount(0)
  await page.locator('.ws-continue summary').click()
  await btn(page,'恢复上次通式和候选').click()
  await btn(page,'全部工具').click()
  await expect(panel.locator('.fc-whole img')).toBeVisible()
  await keep(b)
  const dialog=page.getByRole('dialog',{name:'覆盖已有暂存？'})
  await expect(dialog).toBeVisible()
  const rows=dialog.locator('p[data-cut]')
  await expect(rows).toHaveCount(2)
  const [old,next]=await rows.allInnerTexts()
  expect(next).not.toEqual(old)
  for(const [i,cut] of [a,b].entries()){
    const line=[old,next][i]
    expect(line).toContain('方案 '+(i+1))
    expect(line).toContain(redo?'重做记录':'片段选择')
    expect(line).not.toContain(cut.id)
    for(const part of cut.segments.slice(1)){
      expect(line).toContain(part.site+' '+(part.value.startsWith('O')?'羟基':'氨基'))
    }
  }
  await btn(dialog,'返回选择').click()
  const draft=await (await page.request.get((await saved).url())).json()
  expect(draft.draft[redo?'fragment_redo':'fragment_picks'][0].cut).toBe(a.id)
  expect(await head()).toBeNull()
})

test('同样两根键仍有两种支链归属，换原子顺序不换变量',async({page},info)=>{
  const context=await open(page,info,'F[*:8]([*:23])[*:25]',['FC(O)N','FC(N)O','FC(N)S'])
  const {panel,book,head}=context
  const f=book.fragments[0], target=book.gallery.find(g=>g.id===f.id)
  expect(f.rows.map(r=>r.id)).toEqual(['001','002'])
  expect(f.cuts).toHaveLength(2)
  expect(pairs(f.cuts[0])).toEqual(pairs(f.cuts[1]))
  const picture=panel.locator('.fc-whole img')
  await expect(picture).toBeVisible()
  const src=await picture.getAttribute('src')
  await panel.locator('.fc-bond').first().click()
  await expect(panel).toContainText('包含已点键的方案有 2 种')
  const key=panel.locator('.fc-plan')
  const atoms=async()=>Number(await panel.locator('.fc-parts [data-site="R23"]').getAttribute('data-atoms'))
  const start=await atoms()
  await key.nth(1).click()
  expect(await atoms()).not.toBe(start)
  await expect(picture).toHaveAttribute('src',src)
  const adopt=target.rows[0].atom_map[await atoms()]===2?1:0
  await key.nth(adopt).click()
  const atom=await atoms()
  expect(target.rows.map(r=>r.atom_map[atom])).toEqual([2,3]) // oxygen in each raw input
  await shoot(page,info,'branch-assignment')
  await apply(panel).click()
  await expect(panel).toContainText('已填入 2 条')
  expect(await head()).toBeNull()
})

test('同一浏览器和通式替换清单，原位置不明时保留图和人工核对路径',async({page},info)=>{
  const first=await open(page,info,'F[*:1][*:2]',['FCCC#N'])
  const panel=first.panel
  const old=await panel.locator('.fc-whole img').getAttribute('src')
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  const id=await createProject(page,info.title+' · 第二份')
  await expect(page.getByRole('heading',{name:info.title+' · 第二份',exact:true})).toBeVisible()
  await page.getByLabel('导入清单').setInputFiles({
    name:'second.csv',mimeType:'text/csv',buffer:Buffer.from('ID,SMILES\n001,FC1CCNCC1\n002,FC/C=C/CO'),
  })
  await btn(page,'导入或粘贴通式').click()
  await recognizeFormula(page,'F[*:1][*:2]')
  await btn(page,'预览匹配结果').click()
  await btn(page,'全部工具').click()
  await expect(panel.locator('.fc-thumb img')).toHaveCount(2)
  await panel.locator('.fc-thumb>button').filter({hasText:'待核对'}).click()
  const image=panel.locator('.fc-whole img')
  await expect(image).toBeVisible()
  expect(await image.getAttribute('src')).not.toBe(old)
  await expect(panel.locator('.fc-bond')).toHaveCount(0)
  await expect(apply(panel)).toHaveCount(0)
  await expect(panel.getByRole('alert')).toContainText('连接位置不唯一')
  await btn(panel,'对照原分子 001').click()
  await expect(panel.getByAltText('原分子 001')).toBeVisible()
  await shoot(page,info,'uncertain')
  await panel.locator('.fc-source summary').click()
  await btn(panel,'单独调整 001').click()
  expect((await (await page.request.get('/api/projects/'+id)).json()).project.head_id).toBeNull()
  expect(await first.head()).toBeNull()
})

test('首屏自动项与未定位项分开，原分子可查，不凭空补氢',async({page},info)=>{
  const {panel,book,head}=await open(page,info,'FC([*:4])C#N',['CCC','FCC#N'])
  expect(book.issues.map(r=>r.id)).toEqual(['001'])
  await btn(page,'暂未匹配 1 条').click()
  const pending=page.locator('.preview-pending')
  await expect(pending.locator('.network-grid>div')).toHaveCount(1)
  await pending.getByRole('button',{name:/对照原分子与通式 001/}).click()
  await expect(pending.getByAltText('待核对原分子 001')).toBeVisible()
  await expect(pending.getByAltText('待核对通式')).toBeVisible()
  await expect(pending.locator('.preview-evidence li')).toHaveCount(1)
  await btn(pending,'返回匹配预览').click()
  await panel.getByRole('button',{name:/查看已完成/}).click()
  await expect(panel.locator('.fc-thumb')).toHaveCount(1)
  await expect(panel.locator('.fc-title')).toContainText('002')
  await expect(panel.locator('.fc-whole img')).toBeVisible()
  await expect(apply(panel)).toHaveCount(0)
  expect(await head()).toBeNull()
})

test('芳香氮条件下 R1 不适用，保留氮所在原图且不生成假氢',async({page},info)=>{
  const {head,issues}=await beginProvided(page,info,'ID,SMILES\n001,c1ccncc1')
  await recognizeFormula(page,'c1cc[c:1]([*:1])cc1')
  await page.getByLabel('X 位取值',{exact:true}).fill('X1=C/N')
  await btn(page,'识别并预览').click()
  await btn(page,'预览匹配结果').click()
  const panel=panelOf(page)
  await btn(panel,'按完整片段选择').click()
  await panel.getByRole('button',{name:/查看已完成/}).click()
  const absent=panel.locator('.fc-thumb').filter({hasText:'不适用'})
  await expect(absent).toHaveCount(1)
  await expect(absent.locator('img')).toHaveCount(0)
  await absent.locator('button').click()
  await expect(panel.locator('.fc-whole')).toContainText('X1 为芳香氮')
  await expect(panel.locator('.fc-whole')).not.toContainText('接母核')
  await expect(btn(panel,'返回待处理（0 种片段）')).toBeVisible()
  await expect(panel.locator('.fc-whole img')).toHaveCount(0)
  await btn(panel,'对照原分子 001').click()
  await expect(panel.getByAltText('原分子 001')).toBeVisible()
  await expect(panel.locator('.fc-compare .ws-overlay circle[data-atom="3"]')).toBeVisible()
  await expect(apply(panel)).toHaveCount(0)
  await shoot(page,info,'absent')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('点键约束与试选分开，冲突不会重置已指定的键或提交版本',async({page},info)=>{
  const {panel,head,issues}=await open(page,info,'Fc1cc([*:4][*:5][*:8][*:9])ccc1Cl',['Fc1cc(CCOCC)ccc1Cl'])
  const pins=panel.locator('.fc-whole .fc-bond[data-pinned=true]')
  const bond=n=>panel.locator('.fc-bond[data-bond="'+(n-1)+'"]')
  await expect(panel.locator('.fc-plan')).toHaveCount(4)
  await expect(panel.locator('.fc-options')).toContainText('氧单独归 R5')
  await bond(2).press('Enter')
  await expect(pins).toHaveText(['2'])
  await expect(panel.locator('.fc-plan')).toHaveCount(3)
  await btn(panel,'恢复初始方案').click()
  for(const n of [1,2,3,4])await bond(n).click()
  await expect(panel.getByRole('alert')).toContainText('冲突')
  await expect(pins).toHaveText(['1','2','3'])
  await btn(panel,'比较全部 4 种').click()
  await panel.locator('.fc-plan[aria-pressed=false]').first().click()
  await expect(apply(panel)).toBeDisabled()
  await btn(panel,'保留当前选择').click()
  await expect(pins).toHaveCount(3)
  await btn(panel,'恢复初始方案').click()
  await expect(pins).toHaveCount(0)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

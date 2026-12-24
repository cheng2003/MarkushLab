import { expect, test } from '@playwright/test'
import {writeFile} from 'node:fs/promises'
import {downloadWord} from './fixtures/project.js'
import {openSavedDraft} from './fixtures/saved-draft.js'
import {evidence} from './fixtures/fragment-evidence.js'
import {createHash} from 'node:crypto'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'

test.use({video:process.env.MARKUSH_RECORD==='1'?{mode:'on',size:{width:1440,height:960}}:'off'})
const button=(scope,name)=>scope.getByRole('button',{name,exact:true})
const tails=['CCO','CCN','CCCl','CCBr','CCF','CCS','OCC','OCS','NCN','NCC','NCO','COC','CNC','CSC','OCO']
const sides='Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC OCC OCCC N NC NCC N(C)C S SC C1CC1 C1CCC1 C1CCCC1 C1CCCCC1 C(=O)C C(=O)N C(=O)O'.split(' ')
async function choose(panel,site,n){
  await panel.locator('.fc-plan').and(panel.getByRole('button',{name:new RegExp(site+' '+n+' 个原子')})).click()
  await panel.getByRole('button',{name:/^(应用|选择)此切口/}).click()
}
async function open(page,info,values,core='Fc1cc([*:1][*:2])ccc1[*:3]'){
  const csv=['ID,SMILES',...values.map((v,i)=>String(i+1).padStart(3,'0')+','+v)].join('\n')
  const context=await beginProvided(page,info,csv)
  await recognizeFormula(page,core)
  await button(page,'预览匹配结果').click()
  const panel=page.getByRole('region',{name:'按完整片段选择'})
  await expect(panel.locator('.fc-whole img')).toBeVisible({timeout:90000})
  const pick=n=>({click:()=>choose(panel,'R1',n)})
  return {...context,panel,pick}
}

test('400 个分子以 15 次不同的片段决定完成首次匹配并保存',async({page},info)=>{
  test.setTimeout(270000)
  const values=sides.flatMap(s=>tails.map(t=>'Fc1cc('+t+')ccc1'+s)).slice(0,400)
  const receipt=page.waitForResponse(r=>r.url().endsWith('/drawing/fragment-choices'),{timeout:150000})
  const {issues,head,panel}=await open(page,info,values)
  const book=await (await receipt).json()
  await expect(panel.locator('.fc-thumb')).toHaveCount(15)
  await expect(panel.locator('.fc-thumb img')).toHaveCount(15,{timeout:30000})
  const initial=await panel.locator('.fc-thumb').evaluateAll(async cards=>Promise.all(cards.map(async card=>{
    const img=card.querySelector('img')
    await img.decode()
    if(!img.naturalWidth||!img.naturalHeight)throw new Error('结构图未加载')
    return [card.dataset.id,img.src]
  })))
  const images=new Map(initial)
  expect(new Set(images.values()).size).toBe(15)
  const proof=[]
  expect(await head()).toBeNull()
  const selected=new Set()
  for(let i=0;i<15;i++){
    const label=await panel.locator('.fc-thumb[aria-current=true]>button').getAttribute('aria-label')
    const n=Number(label.match(/示例 (\d+)/)[1])
    expect(selected.has(n)).toBeFalsy()
    selected.add(n)
    if(!i){
      await panel.scrollIntoViewIfNeeded()
      await page.screenshot({path:info.outputPath('fragment-menu.png')})
    }
    // Locate the physical bond by its two original atoms. The input fixes
    // the anchor at 3 and the target at 4,5,6, independent of canonical order.
    const id=await panel.locator('.fc-thumb[aria-current=true]').getAttribute('data-id')
    const item=book.gallery.find(f=>f.id===id)
    const target=n%2?1:2
    const picture=images.get(id)
    await expect(panel.locator('.fc-whole img')).toHaveAttribute('src',picture)
    const hotSpots=await panel.locator('.fc-whole .fc-bond').evaluateAll(els=>els.map(e=>({
      bond:Number(e.dataset.bond),atoms:e.dataset.atoms.split(',').map(Number),
    })))
    const edge=hotSpots.find(h=>h.atoms.map(a=>item.rows[0].atom_map[a]).sort().join(',')===[3+target,4+target].join(','))
    expect(edge).toBeTruthy()
    const key=panel.locator('.fc-whole .fc-bond[data-bond="'+edge.bond+'"]')
    await expect(key).toHaveText(String(edge.bond+1))
    if(i<2){
      // Hit the SVG stroke itself, away from the numbered button.
      await key.scrollIntoViewIfNeeded()
      const hit=panel.locator('.fc-whole [data-hit="'+(edge.bond+1)+'"]')
      const at=await hit.evaluate(line=>{
        for(const t of [.06,.94,.15,.85]){
          const p=line.getPointAtLength(t*line.getTotalLength()).matrixTransform(line.getScreenCTM())
          if(document.elementFromPoint(p.x,p.y)===line)return {x:p.x,y:p.y}
        }
        return null
      })
      expect(at).toBeTruthy()
      await page.mouse.click(at.x,at.y)
    }else await key.click()
    await expect(key).toHaveAttribute('aria-pressed','true')
    const segments=await panel.locator('.fc-parts [data-site]').evaluateAll(els=>els.map(e=>e.dataset.atoms.split(',').map(Number)))
    const digest=createHash('sha256').update(Buffer.from(picture.split(',')[1],'base64')).digest('hex')
    for(const row of item.rows){
      expect(row.ports[0].anchor).toBe(3)
      expect((Number(row.id)-1)%15).toBe(n-1)
      const [near,far]=segments.map(atoms=>atoms.map(a=>row.atom_map[a]).sort())
      expect(near).toEqual([4,5,6].slice(0,target))
      expect(far).toEqual([4,5,6].slice(target))
      expect(row.bond_map[edge.bond]).toBe(3+target)
      proof.push({id:row.id,tail:tails[n-1],fragment:id,smiles:item.structure,svg:digest,near,far,bond:row.bond_map[edge.bond]})
    }
    await expect(panel.locator('.fc-parts img')).toHaveCount(2)
    await expect(panel.getByRole('button',{name:/应用此切口/})).toBeEnabled()
    if(process.env.MARKUSH_RECORD==='1')await panel.screenshot({path:info.outputPath('fragment-'+n+'.png')})
    await panel.getByRole('button',{name:/应用此切口/}).click()
    await expect(panel).toContainText('已选 '+(i+1)+' 种')
  }
  expect(selected.size).toBe(15)
  expect(new Set(proof.map(r=>r.id)).size).toBe(400)
  await writeFile(info.outputPath('images-400.json'),JSON.stringify(proof))
  await expect(panel).toContainText('已填入 400 条')
  await expect(page.locator('.drawing-totals')).toContainText('本图已选 400 / 400')
  await page.screenshot({path:info.outputPath('filled-400.png')})
  const preflight=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'),{timeout:100000})
  await button(page,'检查保存影响').click()
  const response=await preflight
  expect(response.ok()).toBeTruthy()
  const body=response.request().postDataJSON()
  expect(body.fragment_picks).toHaveLength(15)
  expect(new Set(body.fragment_picks.flatMap(p=>p.ids)).size).toBe(400)
  const approved=(await response.json()).strict
  expect(approved.drawing_summary.verified).toBe(400)
  expect(approved.drawing_summary.fragment_picks).toEqual(body.fragment_picks)
  expect(await head()).toBeNull()
  const commit=page.waitForResponse(r=>r.url().endsWith('/drawing/apply'),{timeout:60000})
  await button(page.getByRole('dialog',{name:'批量提取取代基'}),'批量提取取代基并建稿').click()
  const saved=await commit
  expect(saved.ok()).toBeTruthy()
  const revision=(await saved.json()).revision_id
  await page.reload()
  expect(await head()).toBe(revision)
  expect(issues).toEqual([])
})

test('按片段填入不会盖掉手选，撤销、暂存、刷新与重做保留单独例外',async({page},info)=>{
  test.setTimeout(120000)
  const values=sides.slice(0,12).map(s=>'Fc1cc(CCO)ccc1'+s)
  const {issues,head,panel,pick}=await open(page,info,values)
  await pick(2).click()
  await expect(panel).toContainText('已填入 12 条')
  await panel.getByRole('button',{name:/查看已完成/}).click()
  await panel.locator('.fc-source summary').click()
  await button(panel,'单独调整 001').click()
  // Separate R3 values make each family a singleton. Its option buttons apply to one ID.
  const single=page.getByRole('button',{name:/^采用拆分方式 \d+（1 条）$/,pressed:false})
  await expect(single).toHaveCount(1)
  const other='O'+(await single.innerText()).match(/方式 (\d+)/)[1]
  await single.click()
  await expect(panel).toContainText('已填入 11 条')
  await button(panel,'撤销上次片段选择').click()
  await expect(page.locator('.drawing-totals')).toContainText('本图已选 1 / 12')
  await expect(panel.locator('.fc-option').first()).toContainText('跳过 1 条')
  await button(page,'暂存并退出').click()
  await expect(panel).toHaveCount(0)
  await page.reload()
  await page.getByRole('button',{name:/^继续核对暂存的拆分/}).click()
  await button(panel,'重做片段选择').click()
  await expect(panel).toContainText('已填入 11 条')
  await expect(page.locator('.drawing-totals')).toContainText('本图已选 12 / 12')
  const event=page.waitForRequest(r=>r.url().endsWith('/drawing/preview'))
  await button(page,'检查保存影响').click()
  const body=(await event).postDataJSON()
  expect(body.fragment_picks[0].ids).not.toContain('001')
  expect(body.selections.find(p=>p.ids.includes('001')).option).toBe(other)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('关联片段还需联选时不提前填入整条分子',async({page},info)=>{
  const {panel,issues,head}=await open(page,info,['FC(CCO)C(CCN)N','FC(CCO)C(CCO)N'],'FC([*:1][*:2])C([*:3][*:4])N')
  await expect(panel.locator('.fc-thumb')).toHaveCount(3)
  await choose(panel,'R1',2)
  await expect(panel).toContainText('已填入 0 条 · 需联选 2 条')
  await expect(button(page,'检查保存影响')).toBeDisabled()
  await choose(panel,'R3',1)
  await expect(panel).toContainText('已填入 1 条 · 需联选 1 条')
  await choose(panel,'R3',2)
  await expect(panel).toContainText('已选 3 种 · 已填入 2 条')
  await button(panel,'撤销上次片段选择').click()
  await expect(panel).toContainText('已填入 1 条 · 需联选 1 条')
  await button(panel,'重做片段选择').click()
  const preflight=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'))
  await button(page,'检查保存影响').click()
  const response=await preflight
  expect(response.ok()).toBeTruthy()
  expect((await response.json()).strict.drawing_summary.verified).toBe(2)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('先锁定 012 再批选相反切口，撤销不影响已锁定行',async({page},info)=>{
  test.setTimeout(150000)
  const values=sides.slice(0,12).map(s=>'Fc1cc(CCO)ccc1'+s)
  const response=page.waitForResponse(r=>r.url().endsWith('/drawing/fragment-choices'))
  const {panel,issues,head,pick,root}=await open(page,info,values)
  const first=(await (await response).json()).fragments[0]
  const selected=first.cuts.find(c=>c.segments[0].atoms.length===1).options_by_id['012'][0]
  const lookup=panel.getByLabel('查找完整分子编号')
  await lookup.fill('012')
  await lookup.press('Enter')
  await expect(panel.getByAltText('原分子 012')).toBeVisible()
  await button(panel,'全部待处理').click()
  await button(page,'切换原布局').click()
  await expect(lookup).toHaveCount(0)
  await button(page,'使用紧凑布局').click()
  await expect(lookup).toBeVisible()
  await panel.locator('.fc-source summary').click()
  await button(panel,'单独调整 012').click()
  await button(page,'采用拆分方式 '+selected.slice(1)+'（1 条）').click({timeout:10000})
  await page.getByRole('checkbox',{name:'锁定本次选择的 1 条分配结果'}).check({timeout:10000})
  await button(page,'检查保存影响').click()
  const commit=page.waitForResponse(r=>r.url().endsWith('/drawing/apply'))
  // Hold the workspace read after commit. The stale navigation must not
  // become interactive while its cursor still targets the previous head.
  let release
  const gate=new Promise(resolve=>{release=resolve})
  const reading=page.waitForRequest('**/workspace')
  await page.route('**/workspace',async route=>{await gate;await route.continue()},{times:1})
  const modal=page.getByRole('dialog',{name:'批量提取取代基'})
  const submit=button(modal,'批量提取取代基并建稿（1 条）')
  let revision
  try{
    await submit.click({timeout:10000})
    revision=(await (await commit).json()).revision_id
    await reading
    expect(await head()).toBe(revision)
    await expect(modal).toBeVisible({timeout:3000})
    await expect(button(modal,'正在保存…')).toBeDisabled()
  }finally{release()}
  await expect(modal).toHaveCount(0)
  await expect(page.locator('.ws-table')).toBeVisible()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click({timeout:15000})
  await button(page,'编辑当前通式').click({timeout:12000})
  await button(page.getByRole('dialog',{name:'编辑当前通式'}),'预览匹配结果').click({timeout:30000})
  await panel.locator('.fc-plan').and(panel.getByRole('button',{name:/R1 2 个原子/})).click()
  await expect(panel.locator('.fc-counts')).toContainText('11 条待选（共 12 条来源）')
  const item=panel.locator('.fc-option')
  await expect(item).toContainText('可用 11 条 · 跳过 1 条')
  await item.locator('summary').click()
  await expect(item).toContainText(/锁定或受保护 1 条\s+012/)
  await button(panel,'012 查看差异').click()
  await expect(panel).toContainText('012 原有归属')
  await expect(panel.locator('.fc-detail>.fc-parts [data-site="R1"]')).toContainText('1 个原子')
  await expect(panel.getByAltText('原分子 012')).toBeVisible()
  await expect(panel.locator('.fc-detail>.fc-parts img')).toHaveCount(2)
  await panel.locator('.fc-figures').evaluate(el=>el.scrollIntoView({block:'center'}))
  await page.screenshot({path:info.outputPath('protected-012.png')})
  await panel.locator('.fc-detail>.fc-parts').evaluate(el=>el.scrollIntoView({block:'center'}))
  await page.screenshot({path:info.outputPath('protected-012-diff.png')})
  await pick(2).click()
  await expect(panel).toContainText('已填入 11 条')
  await button(panel,'撤销上次片段选择').click()
  await expect(item).toContainText('可用 11 条 · 跳过 1 条')
  await button(panel,'重做片段选择').click()
  const check=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'))
  await button(page,'检查保存影响').click()
  const result=await check
  expect(result.ok()).toBeTruthy()
  expect(result.request().postDataJSON().fragment_picks[0].ids).not.toContain('012')
  expect((await result.json()).strict.drawing_summary.verified).toBe(12)
  expect(await head()).toBe(revision)
  const applied=page.waitForResponse(r=>r.url().endsWith('/drawing/apply'))
  await button(modal,'确认保存新版本').click({timeout:15000})
  const next=(await (await applied).json()).revision_id
  await expect(page.locator('.ws-table')).toBeVisible()
  await page.reload()
  expect(await head()).toBe(next)
  const review=await (await page.request.get(root+'/revisions/'+next+'/workspace/variables')).json()
  await writeFile(info.outputPath('twelve-review.json'),JSON.stringify(review))
  const items=review.fragment_sets
  expect(items).toHaveLength(1)
  expect(items[0].plans.map(p=>p.sources.length)).toEqual([11,1])
  expect(items[0].plans[1].sources[0]).toMatchObject({id:'012',locked:true,atoms:[[4],[5,6]],bonds:[4]})
  await evidence(page,info,'twelve-matrix',page,items)
  await button(page,'取代基汇总与去重').click()
  await evidence(page,info,'twelve-summary',page,items)
  await button(page,'按化合物').click()
  for(const [file,label,title] of [['sources','导出取代基来源表',/^下载来源表 Word/],['actual','导出具体取代基',/^下载具体取代基 Word/]]){
    await button(page,label).click()
    const dialog=page.getByRole('dialog')
    await evidence(page,info,'twelve-'+file,dialog,items)
    const doc=await downloadWord(page,dialog.getByRole('button',{name:title}))
    await doc.saveAs(info.outputPath('twelve-'+file+'.docx'))
    await button(dialog,'返回核对').click()
  }
  await openSavedDraft(page)
  await evidence(page,info,'twelve-preview',page.locator('.wd-paper'),items)
  const doc=await downloadWord(page,page.getByRole('link',{name:'导出待核对稿 Word'}))
  await doc.saveAs(info.outputPath('twelve.docx'))
  expect(issues).toEqual([])
})

test('对称支链只排除无法唯一定位的切口，其余切法仍可一次用于两个编号',async({page},info)=>{
  const values=['Cl','Br'].map(s=>'Fc1cc(C#CC(C)(C)O)ccc1'+s)
  const {issues,head,panel,pick}=await open(page,info,values)
  await expect(panel).toContainText('2 条另有对称切法')
  await expect(panel.locator('.fc-plan')).toHaveCount(2)
  await expect(button(page,'检查保存影响')).toBeDisabled()
  await pick(2).click()
  await expect(panel).toContainText('已选 1 种 · 已填入 2 条')
  const checking=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'))
  await button(page,'检查保存影响').click()
  const result=await checking
  expect(result.ok()).toBeTruthy()
  expect((await result.json()).strict.drawing_summary.verified).toBe(2)
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

import {test,expect} from '@playwright/test'
import {writeFile} from 'node:fs/promises'
import {beginProvided,recognizeFormula} from './fixtures/workspace-import.js'
import {downloadWord} from './fixtures/project.js'
import {evidence} from './fixtures/fragment-evidence.js'
import {openSavedDraft} from './fixtures/saved-draft.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Synthetic projects on the local test server only')
test.use({video:process.env.MARKUSH_RECORD==='1'?{mode:'on',size:{width:1440,height:960}}:'off'})
const button=(root,name)=>root.getByRole('button',{name,exact:typeof name==='string'})
const tails='CCO CCN CCCl CCBr CCF CCS OCC OCS NCN NCC NCO COC CNC CSC OCO'.split(' ')
const sides='Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC OCC OCCC N NC NCC N(C)C S SC C1CC1 C1CCC1 C1CCCC1 C1CCCCC1 C(=O)C C(=O)N C(=O)O'.split(' ')

// Both SMILES traversals describe the same labelled scaffold. The expected
// atoms below follow the input grammar, independently of the candidate order.
function specimens(reverse,mixed) {
  const core=reverse?'[*:3]c1ccc([*:1][*:2])cc1F':'Fc1cc([*:1][*:2])ccc1[*:3]'
  const rows=Array.from({length:400},(_,i)=>{
    const k=reverse?(137*i+199)%400:i
    const t=k%tails.length, tail=tails[t], side=sides[Math.floor(k/tails.length)]
    const size=side.match(/Cl|Br|[A-Z]/g).length
    const start=reverse?6+size:4
    // In this three-atom series a terminal halogen stays with its carbon.
    // A terminal O, N or S leaves the preceding alkyl unit intact.
    const units=tail.match(/Cl|Br|[A-Z]/g)
    const alkylLink=units[0]==='C'&&units[1]==='C'&&['O','N','S'].includes(units[2])
    const split=mixed?1+t%2:alkylLink?2:1
    const atoms=[start,start+1,start+2]
    const smiles=reverse?'c1(F)c('+side.replaceAll('1','2')+')ccc('+tail+')c1':'Fc1cc('+tail+')ccc1'+side
    return {id:String(k+1).padStart(3,'0'),line:i+2,tail,side,smiles,anchor:start-1,bond:start+split-1,
      R1:atoms.slice(0,split),R2:atoms.slice(split),R3:Array.from({length:size},(_,a)=>(reverse?3:10)+a)}
  })
  return {core,rows}
}

for(const reverse of [false,true])for(const mixed of [false,true]){
  const mode=(mixed?'fragments':'position')+(reverse?'-reverse':'')
  test('400 条保存重开并导出 · '+mode,async({page},info)=>{
    test.setTimeout(420000)
    const {core,rows}=specimens(reverse,mixed)
    const byId=new Map(rows.map(r=>[r.id,r]))
    const csv=['ID,SMILES',...rows.map(r=>r.id+','+r.smiles)].join('\n')
    const json=(file,x)=>writeFile(info.outputPath(file+'.json'),JSON.stringify(x))
    await json('expected',{core,rows})
    await writeFile(info.outputPath('input.csv'),csv)
    await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/,r=>r.abort())
    await page.route('**/demo*',r=>r.abort())
    const timing={}
    let start
    page.on('request',r=>{if(r.url().includes('/imports?start=validate_only'))start=Date.now()})
    const {root,issues,head}=await beginProvided(page,info,csv)
    await expect(page.getByLabel('粘贴通式文本',{exact:true})).toBeEditable()
    timing.import=Date.now()-start
    await recognizeFormula(page,core)
    const choices=page.waitForResponse(r=>r.url().endsWith('/drawing/fragment-choices'),{timeout:150000})
    start=Date.now()
    await button(page,'预览匹配结果').click()
    await button(page,'全部工具').click()
    const panel=page.getByRole('region',{name:'按完整片段选择'})
    await expect(panel.locator('.fc-whole img')).toBeVisible({timeout:150000})
    const book=await (await choices).json()
    await json('menu',book)
    await expect(panel.locator('.fc-thumb img')).toHaveCount(15)
    const loaded=await panel.locator('.fc-thumb img').evaluateAll(images=>Promise.all(images.map(async im=>{
      await im.decode()
      return im.naturalWidth&&im.naturalHeight?im.src:null
    })))
    expect(loaded.every(Boolean)).toBe(true)
    expect(new Set(loaded).size).toBe(15)
    timing.gallery=Date.now()-start
    expect(await head()).toBeNull()
    await button(panel.locator('.fc-filters'),'R1—R2').click()
    await expect(page.locator('.fc-formula [aria-pressed=true]')).toHaveCount(2)
    await page.screenshot({path:info.outputPath('gallery.png')})
    const decisions=[]
    const preview=page.waitForResponse(r=>r.url().endsWith('/drawing/preview'),{timeout:210000})
    start=Date.now()
    if(mixed){
      for(let i=0;i<15;i++){
        const active=panel.locator('.fc-thumb[aria-current=true]')
        const id=await active.getAttribute('data-id')
        const item=book.gallery.find(f=>f.id===id)
        const target=byId.get(item.rows[0].id)
        expect(decisions.map(d=>d.tail)).not.toContain(target.tail)
        // The thumbnail advances before a cold cut-map request has rendered
        // its bond layer. evaluateAll alone returns [] during that interval.
        const bonds=panel.locator('.fc-whole .fc-bond')
        await expect(bonds.first()).toBeVisible()
        const hot=await bonds.evaluateAll(nodes=>nodes.map(b=>({
          bond:Number(b.dataset.bond),atoms:b.dataset.atoms.split(',').map(Number)
        })))
        const edge=hot.find(h=>h.atoms.map(a=>item.rows[0].atom_map[a]).sort((a,b)=>a-b).join()===
          [target.R1.at(-1),target.R2[0]].join())
        expect(edge).toBeTruthy()
        const hit=panel.locator('.fc-whole .fc-bond[data-bond="'+edge.bond+'"]')
        await hit.click()
        await expect(hit).toHaveAttribute('aria-pressed','true')
        for(const row of item.rows){
          const ref=byId.get(row.id)
          expect(ref.tail).toBe(target.tail)
          expect(row.bond_map[edge.bond]).toBe(ref.bond)
          expect(row.ports[0].anchor).toBe(ref.anchor)
        }
        decisions.push({tail:target.tail,bond:edge.bond,ids:item.rows.map(r=>r.id)})
        await button(panel,/^应用此切口/).click()
        await expect(panel).toContainText('已选 '+(i+1)+' 种')
      }
      await expect(page.locator('.drawing-totals')).toContainText('本图已选 400 / 400')
      timing.decisions=Date.now()-start
      start=Date.now()
      await button(page,'核验并查看保存影响').click()
    }else{
      const positions=page.getByRole('region',{name:'批量设置切分位置'})
      const first=button(positions,/切在第 1 个基团段后/)
      await expect(first).toContainText('400 条')
      decisions.push({position:1,ids:rows.map(r=>r.id)})
      await first.click()
      timing.decisions=Date.now()-start
    }
    await json('decisions',decisions)
    expect(new Set(decisions.flatMap(d=>d.ids)).size).toBe(400)
    const checked=await preview
    expect(checked.status()).toBe(200)
    const {strict}=await checked.json()
    await json('approval',strict.drawing_summary)
    expect(strict.drawing_summary.verified).toBe(400)
    const origins=Object.values(strict.drawing_summary.batch_sources)
    expect(origins).toHaveLength(400)
    if(!mixed)expect(new Set(origins)).toEqual(new Set(['按位置批选']))
    expect(strict.lost).toHaveLength(0)
    timing.verify=Date.now()-start
    expect(await head()).toBeNull()
    const dialog=page.getByRole('dialog',{name:'批量提取取代基'})
    await expect(dialog).toBeVisible()
    await page.screenshot({path:info.outputPath('impact.png')})
    const saved=page.waitForResponse(r=>r.url().endsWith('/drawing/apply'),{timeout:90000})
    start=Date.now()
    await button(dialog,/^(创建基础稿并查看正文|建稿并核对取代基)/).click()
    const response=await saved
    expect(response.status()).toBe(202)
    const revision=(await response.json()).revision_id
    timing.commit=Date.now()-start
    await expect(page.locator('.ws-table,.wd-paper').first()).toBeVisible({timeout:90000})
    start=Date.now()
    await page.reload()
    await expect(page.getByRole('navigation',{name:'工作步骤'})).toBeVisible()
    await button(page.getByRole('navigation',{name:'工作步骤'}),/取代基核对/).click()
    await expect(page.locator('.ws-table')).toBeVisible({timeout:90000})
    timing.reopen=Date.now()-start
    expect(await head()).toBe(revision)
    const res=await page.request.get(root+'/revisions/'+revision+'/workspace/variables')
    expect(res.status()).toBe(200)
    const view=await res.json()
    await json('review',view)
    expect(view.rows).toHaveLength(400)
    expect(view.fragment_pending).toHaveLength(0)
    expect(view.fragment_sets).toHaveLength(15)
    const sources=new Map()
    for(const item of view.fragment_sets){
      expect(item.plans).toHaveLength(1)
      const plan=item.plans[0]
      expect(plan.segments.map(p=>p.site)).toEqual(['R1','R2'])
      for(const s of plan.sources){
        expect(sources.has(s.id)).toBeFalsy()
        sources.set(s.id,s)
      }
    }
    expect(sources.size).toBe(400)
    for(const [idx,row] of view.rows.entries()){
      const ref=rows[idx]
      expect([row.id,row.line,row.status,row.rebuilt]).toEqual([ref.id,ref.line,'verified',true])
      const source=sources.get(row.id)
      expect(source.origin).toBe(mixed?'批量应用':'按位置批选')
      expect([source.line,source.atoms,source.bonds]).toEqual([ref.line,[ref.R1,ref.R2],[ref.bond]])
      for(const site of ['R1','R2','R3']){
        const cell=row.cells['0/'+site]
        expect(cell).toHaveLength(1)
        expect(cell[0].atoms.slice().sort((a,b)=>a-b)).toEqual(ref[site])
      }
    }
    await button(page,'取代基汇总与去重').click()
    await evidence(page,info,'summary',page,view.fragment_sets)
    await button(page,'按化合物').click()
    await button(page,'导出取代基来源表').click()
    const sourceDialog=page.getByRole('dialog')
    await evidence(page,info,'export',sourceDialog,view.fragment_sets)
    start=Date.now()
    const doc=await downloadWord(page,button(sourceDialog,/^下载来源表 Word/))
    await doc.saveAs(info.outputPath('sources.docx'))
    timing.sources=Date.now()-start
    await button(sourceDialog,'返回核对').click()
    await openSavedDraft(page)
    await button(page,'导出设置').click()
    for(const title of ['指定变量的实际取值','核对结果及结构对应表'])
      await page.getByLabel(title,{exact:true}).check()
    const options=page.locator('.wd-options').first()
    for(const label of await options.locator('label').all()){
      if(!['指定变量的实际取值','核对结果及结构对应表'].includes((await label.innerText()).trim()))
        await label.getByRole('checkbox').uncheck()
    }
    await expect(page.locator('.wd-appendix tbody tr')).toHaveCount(400)
    await evidence(page,info,'preview',page.locator('.wd-paper'),view.fragment_sets)
    start=Date.now()
    const paper=await downloadWord(page,page.getByRole('link',{name:'导出待核对稿 Word'}))
    await paper.saveAs(info.outputPath('draft.docx'))
    timing.draft=Date.now()-start
    await json('timing',timing)
    expect(issues).toEqual([])
  })
}

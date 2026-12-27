import {openDraftAction,openProject,importDraft} from './fixtures/project.js'
import {test, expect} from '@playwright/test'

const headers = {'X-Markush-Request':'1'}
const button = (root,name)=>root.getByRole('button',{name,exact:true})
const image = (page,id)=>page.getByRole('img',{name:'分子 '+id,exact:true})
const trace = page=>page.locator('details.input-assignment-trace')
const picker = page=>page.getByLabel('选择分子',{exact:true})
const chip = (page,name)=>page.locator('.trace-chip').filter({hasText:name})

test.afterEach(async ({page})=>{
  expect((await page.pageErrors()).map(error=>error.message)).toEqual([])
})

async function project(page,name,rows,auto=false) {
  const id=await openProject(page,name)
  const root='/api/projects/'+id
  const file={name:'trace.csv',mimeType:'text/csv',buffer:Buffer.from(['id,SMILES',...rows].join('\n'))}
  if (auto) {
    await importDraft(page,file)
    return {root}
  }
  const upload=await page.request.post(root+'/imports',{headers,multipart:{file}})
  expect(upload.ok()).toBe(true)
  const {batch_id}=await upload.json()
  return {root,batch_id}
}

// Check both the SMILES atom order requested by the screen and the actual
// highlights and attachment bond in RDKit's returned SVG, independently of the trace API.
async function expectAtoms(img,smiles,atoms,attachment) {
  await expect(img).toHaveAttribute('src',/highlight=/)
  const result=await img.evaluate(async (node,edge)=>{
    await node.decode()
    const url=new URL(node.currentSrc)
    const svg=new DOMParser().parseFromString(await (await fetch(url)).text(),'image/svg+xml')
    return {
      smiles:url.searchParams.get('smiles'),
      atoms:[...svg.querySelectorAll('ellipse')].map(e=>Number(e.getAttribute('class').slice(5))).sort((a,b)=>a-b),
      attached:!!svg.querySelector('path.atom-'+edge[0]+'.atom-'+edge[1]),
    }
  },attachment)
  expect(result).toEqual({smiles,atoms,attached:true})
}

test('追溯氯位点与原图共用原子顺序，清除与切行、换版同步',async ({page},info)=>{
  await page.setViewportSize({width:1366,height:768})
  const raw='Clc1ccc(CC)cc1'
  await project(page,'追溯 · 氯与乙基',['A,'+raw,'B,Fc1ccc(CC)cc1','C,Brc1ccc(CC)cc1'],true)
  const a=image(page,'A')
  const detail=trace(page)
  const chlorine=chip(page,'氯')
  await expect(chlorine).toHaveAttribute('title','在原分子中查看 R1')
  await expect(chlorine).not.toContainText('Cl[*:1]')
  await chlorine.click()
  // Cl is atom 0 attached to aromatic C1. Canonical atom 0 is the terminal ethyl carbon.
  await expectAtoms(a,raw,[0],[0,1])
  await detail.locator('> summary').click()
  await button(detail,'高亮原分子位置').click()
  const inset=detail.getByRole('img',{name:'原分子中的片段位置'})
  await expectAtoms(inset,raw,[0],[0,1])
  await page.locator('.structure-card').filter({has:a}).screenshot({path:info.outputPath('trace-chlorine.png')})
  await button(page,'清除高亮').click()
  await expect(a).not.toHaveAttribute('src',/highlight=/)
  await expect(inset).toHaveCount(0)
  await chlorine.click()
  await picker(page).selectOption('B')
  await expect(chip(page,'氟')).toHaveAttribute('aria-pressed','false')
  await expect(image(page,'B')).not.toHaveAttribute('src',/highlight=/)
  await picker(page).selectOption('A')
  await chlorine.click()
  await detail.locator('> summary').click()
  await button(detail,'锁定当前拆分结果').click()
  await expect(page.locator('.assignment-decisions')).toContainText('已锁定拆分结果 1 条')
  await expect(chlorine).toHaveAttribute('aria-pressed','false')
  await expect(a).not.toHaveAttribute('src',/highlight=/)
  await expect(inset).toHaveCount(0)
})

test('由矩阵及片段定位原图并返回原入口，区分甲基与氟的高亮',async ({page},info)=>{
  await page.setViewportSize({width:1093,height:614})
  const raw='Fc1nccc(C)c1'
  const {root,batch_id}=await project(page,'追溯 · 组合与片段',['P1,'+raw,'P2,Fc1nccc(CC)c1','P3,Clc1nccc(C)c1'])
  const saved=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'组合矩阵',
    groups:[{name:'吡啶',core:'[*:1]c1nccc([*:2])c1',assignments:{
      P1:['F[*:1]','C[*:2]'],P2:['F[*:1]','CC[*:2]'],P3:['Cl[*:1]','C[*:2]'],
    }}]}})
  expect(saved.ok()).toBe(true)
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  await chip(page,'甲基').click()
  await expectAtoms(image(page,'P1'),raw,[6],[5,6])
  await chip(page,'氟').click()
  await expectAtoms(image(page,'P1'),raw,[0],[0,1])
  await page.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  const matrix=page.getByRole('region',{name:'成文组合矩阵'})
  await button(matrix,'P2').click()
  async function roundTrip(origin,id,label,line) {
    await origin.click()
    await expect(picker(page)).toHaveValue(id)
    await expect(trace(page)).toHaveAttribute('open','')
    await expect(trace(page)).toContainText('输入第 '+line+' 行 · 还原一致')
    await expect(image(page,id)).not.toHaveAttribute('src',/highlight=/)
    await expect(image(page,id)).toBeInViewport({ratio:0.95})
    const back=button(page,'返回'+label)
    await expect(back).toBeInViewport({ratio:1})
    await page.screenshot({path:info.outputPath('locate-'+id+'.png')})
    await back.click()
    await expect(origin).toBeFocused()
    await expect(origin).toBeInViewport({ratio:1})
  }
  await roundTrip(button(matrix,'溯源 P2'),'P2','组合',3)
  await expect(button(matrix,'P2')).toHaveAttribute('aria-pressed','true')
  await page.getByRole('button',{name:/^取代基来源/}).click()
  const fragments=page.getByRole('region',{name:'取代基来源',exact:true})
  await fragments.getByRole('searchbox').fill('Cl')
  await roundTrip(button(fragments,'P3'),'P3','取代基来源',4)
  await expect(fragments.getByRole('searchbox')).toHaveValue('Cl')
})

test('候选骨架的多处对齐沿用规范 SMILES，定位后可回到失败明细',async ({page},info)=>{
  const raw='Clc1ccc(Oc2ccc(CC)cc2)cc1'
  const key='CCc1ccc(Oc2ccc(Cl)cc2)cc1'
  const {root,batch_id}=await project(page,'追溯 · 两处骨架对齐',['A,'+raw])
  const job=await page.request.post(root+'/batches/'+batch_id+'/decompose',{headers,data:{core:'c1ccccc1'}})
  expect(job.ok()).toBe(true)
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await page.getByText('高级设置',{exact:true}).click()
  await button(page,'指定骨架拆分').click()
  await page.getByText('查看失败结构或对齐位置',{exact:true}).click()
  const origin=button(page,'查看对齐 1')
  await origin.click()
  await expectAtoms(image(page,'A'),key,[2,3,4,5,14,15],[1,2])
  await page.screenshot({path:info.outputPath('candidate-ring.png')})
  await button(page,'返回原处').click()
  await expect(origin).toBeFocused()
  await button(page,'查看对齐 2').click()
  await expectAtoms(image(page,'A'),key,[7,8,9,10,12,13],[6,7])
  await button(page,'清除对齐高亮').click()
  await expect(image(page,'A')).not.toHaveAttribute('src',/highlight=/)
})

test('复杂取值保留片段图和连接端点，失败行定位后重试仅加载本行', async ({page},info)=>{
  await page.setViewportSize({width:1366,height:768})
  const raw='CCc1ccc(OCCN2CCOCC2)cc1'
  const {root,batch_id}=await project(page,'追溯 · 异常行',['A,'+raw,'B,Clc1ccc(CC)cc1'])
  const fragment='[*:1]OCCN1CCOCC1'
  const saved=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'复杂取值和失败行',
    groups:[{name:'苯环',core:'CCc1ccc([*:1])cc1',assignments:{A:[fragment], B:['F[*:1]']}}]}})
  expect(saved.ok()).toBe(true)
  const {revision_id}=await saved.json()
  await page.route('**'+root+'/revisions/'+revision_id+'/input-traces/3',
    route=>route.fulfill({status:503,json:{detail:'临时中断'}}),{times:1})
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  const quick=chip(page,'R1')
  const thumb=quick.getByRole('img',{name:'片段结构'})
  await expect(quick).toHaveAttribute('title','在原分子中查看 R1')
  await expect(quick).not.toContainText('OCCN')
  await expect(page.locator('.trace-quick-bar')).toContainText('波浪线标示连接端')
  await thumb.evaluate(img=>img.decode())
  const url=new URL(await thumb.getAttribute('src'),page.url())
  expect(url.searchParams.get('smiles')).toBe(fragment)
  expect(url.searchParams.get('substituent')).toBe('true')
  await thumb.click()
  await expectAtoms(image(page,'A'),raw,[6,7,8,9,10,11,12,13,14],[5,6])
  // A selected chip must keep its R label legible while the pointer is still over it.
  await expect.poll(()=>quick.evaluate(button=>{
    const luminance=rgb=>rgb.match(/\d+/g).slice(0,3).reduce((sum,channel,i)=>{
      const s=Number(channel)/255
      return sum+[.2126,.7152,.0722][i]*(s<=.04045?s/12.92:((s+.055)/1.055)**2.4)
    },0)
    const fg=luminance(getComputedStyle(button.querySelector('strong')).color)
    const bg=luminance(getComputedStyle(button).backgroundColor)
    return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05)
  })).toBeGreaterThanOrEqual(4.5)
  await page.locator('.structure-card').filter({has:image(page,'A')}).screenshot({path:info.outputPath('trace-quick.png')})
  await trace(page).locator('> summary').click()
  await trace(page).getByText('查看 R1 片段图').click()
  const structure=trace(page).getByRole('img',{name:'R1 的片段结构',exact:true})
  await structure.scrollIntoViewIfNeeded()
  await structure.evaluate(img=>img.decode())
  expect(new URL(await structure.getAttribute('src'),page.url()).searchParams.get('smiles')).toBe(fragment)
  await trace(page).screenshot({path:info.outputPath('trace-complex.png')})
  await button(page,'逐分子明细').click()
  const origin=button(page.locator('.finding-row').filter({hasText:'分子 B'}),'定位')
  await origin.click()
  await expect(image(page,'B')).toBeInViewport({ratio:0.95})
  await expect(picker(page)).toHaveValue('B')
  await expect(thumb).toHaveCount(0)
  await button(page,'重新加载明细').click()
  await expect(trace(page)).toContainText('输入第 3 行 · 还原与输入结构不一致')
  await expect(image(page,'B')).not.toHaveAttribute('src',/highlight=/)
  await button(page,'返回原处').click()
  await expect(origin).toBeFocused()
})

test('相连 R 位按原值绘图，等价位置仅允许分别查看', async ({page},info)=>{
  await page.setViewportSize({width:1093,height:614})
  const {root,batch_id}=await project(page,'追溯 · 相连变量',['S,C[SH](C)(=O)Nc1ccccc1'])
  const fragment='N([*:1])S(=O)(C)[*:3]'
  const saved=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'相连变量',
    groups:[{name:'相连组',core:'c1ccccc1[*:1][*:2]',assignments:{S:['R1='+fragment,'R2=C[*:3]']}}]}})
  expect(saved.ok()).toBe(true)
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  const quick=chip(page,'R1')
  await expect(quick).not.toHaveAttribute('title',/\[\*:/)
  await expect(quick).toBeDisabled()
  const thumb=quick.getByRole('img',{name:'片段结构'})
  await thumb.evaluate(img=>img.decode())
  expect(new URL(await thumb.getAttribute('src'),page.url()).searchParams.get('smiles')).toBe(fragment)
  const bar=page.locator('.trace-quick-bar')
  await expect(bar).not.toContainText('点选高亮')
  await expect(image(page,'S')).not.toHaveAttribute('src',/highlight=/)
  await button(bar,'位1').first().click()
  await expect(image(page,'S')).toHaveAttribute('src',/highlight=/)
  await bar.screenshot({path:info.outputPath('trace-linked.png')})
})

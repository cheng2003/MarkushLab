import {test,expect} from '@playwright/test'
import {beginProvided,recognizeFormula} from './fixtures/workspace-import.js'
import {downloadWord} from './fixtures/project.js'
import {reviewOrRun,reviewViewport} from './fixtures/manualReview.js'

test('窄屏复核锁定的 012，按来源定位 001，实际只下载 R1',async ({page},info)=>{
  await reviewViewport(page, info)
  test.setTimeout(150000)
  const button=(scope,name)=>scope.getByRole('button',{name,exact:true})
  const sides='Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC'.split(' ')
  const csv=['ID,SMILES',...sides.map((s,i)=>String(i+1).padStart(3,'0')+',Fc1cc(CCO)ccc1'+s)].join('\n')
  const {head,root,issues}=await beginProvided(page,info,csv)
  const versions=async()=>(await (await page.request.get(root)).json()).versions
  await recognizeFormula(page,'Fc1cc([*:1][*:2])ccc1[*:3]')
  const fragments=page.waitForResponse('**/drawing/fragment-choices')
  await button(page,'预览匹配结果').click()
  await button(page,'全部工具').click()
  const panel=page.getByRole('region',{name:'按完整片段选择'})
  const first=(await (await fragments).json()).fragments[0]
  const option=first.cuts.find(c=>c.segments[0].atoms.length===1).options_by_id['012'][0]
  await panel.locator('.fc-source summary').click()
  await button(panel,'单独调整 012').click()
  await button(page,'采用拆分方式 '+option.slice(1)+'（1 条）').click()
  await page.getByRole('checkbox',{name:'锁定本次选择的 1 条分配结果'}).check()
  await button(page,'保存部分稿…').click()
  await button(page,'建待核对稿（1 条）').click()
  await expect(page.locator('.ws-table')).toBeVisible()
  const firstHead=await head()
  const before=await versions()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await button(page,'编辑当前通式').click()
  await button(page.getByRole('dialog',{name:'编辑当前通式'}),'预览匹配结果').click()
  await button(page,'全部工具').click()
  await panel.locator('.fc-plan').and(panel.getByRole('button',{name:/R1 2 个原子/})).click()
  await expect(panel.locator('.fc-option')).toContainText('可用 11 条 · 跳过 1 条')
  await panel.locator('.fc-option summary').first().click()
  await page.screenshot({animations:'disabled',path:info.outputPath('before-locked-batch.png')})
  const submitted=[]
  page.on('request',request=>{
    if(request.url().endsWith('/drawing/preview'))submitted.push(request.postDataJSON())
  })
  await reviewOrRun(page,info,'locked',
    '点「012 查看差异」，比较原来的 R1（1 个原子）和拟选的 2 个原子。应用此切口、撤销、重做，再核验并保存新版本。刷新后核对 012 和 001，选 001 的 R1，点「导出具体取代基」和「仅选 R1」，停在下载前。',
    async ()=>{
      await button(panel,'012 查看差异').click()
      await expect(panel.locator('.fc-detail>.fc-parts [data-site="R1"]')).toContainText('1 个原子')
      await panel.getByRole('button',{name:/^应用此切口（11 条）/}).click()
      await button(panel,'撤销上次片段选择').click()
      await expect(panel.locator('.fc-option')).toContainText('可用 11 条 · 跳过 1 条')
      await button(panel,'重做片段选择').click()
      await button(page,'核验并查看保存影响').click()
      const submit=button(page.getByRole('dialog',{name:'批量提取取代基'}),'保存新版本')
      await expect(submit).toBeEnabled()
      expect(await head()).toBe(firstHead)
      await submit.click()
      await expect(page.locator('.ws-table')).toBeVisible()
      await page.reload()
      await page.getByRole('button',{name:/^核对 012 R1 /}).click()
      await button(page,'查看完整片段与切口').click()
      const saved=page.getByRole('dialog',{name:'已保存的完整片段与切口'})
      await saved.getByLabel('核对编号').selectOption('001')
      await button(saved,'定位 001 · R1').click()
      await expect(page.locator('.ws-table tr[aria-selected=true]')).toContainText('001')
      await button(page,'导出具体取代基').click()
      await button(page,'仅选 R1').click()
    })
  await expect(page.getByRole('dialog')).toContainText('待导出 1 个变量 · 2 种取值')
  expect(submitted).toHaveLength(1)
  expect(submitted[0].fragment_picks[0].ids).toHaveLength(11)
  expect(submitted[0].fragment_picks[0].ids).not.toContain('012')
  expect(await versions()).toHaveLength(before.length+1)
  const path=root+'/revisions/'+await head()+'/workspace/variables'
  const review=await (await page.request.get(path)).json()
  const plans=review.fragment_sets[0].plans
  expect(plans.map(p=>p.sources.length)).toEqual([11,1])
  expect(plans[1].sources[0]).toMatchObject({id:'012',locked:true,atoms:[[4],[5,6]]})
  expect(plans[0].sources.find(s=>s.id==='001').atoms[0]).toEqual([4,5])
  const word=page.waitForRequest('**'+path+'/word')
  const doc=await downloadWord(page,button(page,'下载具体取代基 Word（1 个变量）'))
  expect((await word).postDataJSON()).toMatchObject({
    actual:true,digest:review.digest,variables:[review.variables.find(v=>v.label==='R1').key],
  })
  await doc.saveAs(info.outputPath('R1.docx'))
  expect(issues).toEqual([])
})

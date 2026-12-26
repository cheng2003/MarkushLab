import {openDraftAction,openProject,importDraft,downloadWord} from './fixtures/project.js'
import { test, expect } from '@playwright/test'
import { join } from 'node:path'
import { pdf } from './fixtures/pdf.js'

test.use({ actionTimeout: 12000 })

const action=(page,name)=>page.getByRole('button',{name,exact:true})
const step=(page,name)=>page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:new RegExp(name)})
async function openOpinions(page){
  await action(page,'版本记录').click()
  await action(page,'审核意见').click()
}
const ORIGINAL = ['Cc1ccnc(F)c1', 'CCc1ccnc(F)c1', 'Cc1ccnc(Cl)c1']
const ADDITION = 'CCc1ccnc(Cl)c1'
const PROPOSAL = '独立项新增 R1 为氯、R2 为乙基的一组，从属项保留三组基础组合。'

async function upload(page, {title,kind,buffer,excerpt,wrongFile=false}) {
  const reference=kind==='case'
  if (!reference) {
    await openOpinions(page)
    await page.getByLabel('审核任务').selectOption('layering')
    await page.getByRole('button',{name:'前往选证据',exact:true}).click()
  }
  await page.getByRole('button',{name:reference?'上传参考专利':'上传 PDF',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:reference?'上传参考专利 PDF':'上传申请材料'})
  for (const label of ['材料标题','公开号','公开日','结构标签']) await expect(dialog.getByLabel(label,{exact:true})).toHaveCount(0)
  const category=dialog.getByRole('combobox',{name:'材料类别',exact:true})
  if (reference) await expect(category).toHaveCount(0)
  else await category.selectOption(kind)
  const file=dialog.getByLabel('PDF 文件')
  const submit=dialog.getByRole('button',{name:'上传并解析',exact:true})
  if (wrongFile) {
    await file.setInputFiles({name:'synthetic.pdf',mimeType:'application/pdf',buffer:Buffer.from('not a PDF')})
    await submit.click()
    await expect(dialog.getByRole('alert')).toHaveText('请上传 PDF。')
    await expect(dialog.locator('[name="kind"]')).toHaveValue(kind)
  }
  await file.setInputFiles({name:`${title}.PDF`,mimeType:'application/pdf',buffer})
  await submit.click()
  await page.locator('.material-list').getByText(title,{exact:true}).click()
  const item=page.locator('.evidence-item').filter({hasText:excerpt})
  await expect(item).toBeVisible({timeout:15000})
  await item.getByRole('checkbox').check()
}

test('Stage 2 · 从 CSV 基础稿到分层建议、采纳和 Word', async ({page},testInfo)=>{
  const errors=[]
  page.on('pageerror',error=>errors.push(error.message))
  const root='/api/projects/'+await openProject(page,'合成吡啶分层验收')
  await importDraft(page,{name:'synthetic-pyridines.csv',mimeType:'text/csv',
    buffer:Buffer.from('no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n')})
  await expect(page.locator('.stat').filter({hasText:'整稿还原'}).locator('strong')).toHaveText('3 / 3',{timeout:18000})
  const editFullRules=page.getByRole('button',{name:'编辑通式与组合规则',exact:true})
  await page.getByText('高级设置',{exact:true}).click()
  await editFullRules.click()
  const base=page.getByRole('dialog',{name:'编辑基础 Markush规则'})
  await base.getByText('比较候选通式',{exact:true}).click()
  await base.getByRole('button',{name:'使用候选 C1-B',exact:true}).click()
  await base.getByRole('checkbox',{name:'将允许组合作为取代基组合限制写入正文'}).check()
  await base.getByRole('button',{name:'另存新版本并核验',exact:true}).click()
  const impact=page.getByRole('dialog',{name:'核对保存影响'})
  await expect(impact).toContainText('请确认归组')
  await impact.getByRole('button',{name:'确认并保存待核对稿'}).click()
  await expect(base).toBeHidden()
  await step(page,'取代基核对').click()
  await openDraftAction(page,'稿件审核')
  const core=page.locator('.structure-smiles').filter({hasText:'骨架 SMILES'})
  await core.getByText('骨架 SMILES',{exact:true}).click()
  await expect(core.getByText('c1cc([*:2])cc([*:1])n1',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeEnabled({timeout:15000})
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  await page.getByRole('dialog').getByRole('button',{name:'确认并进入分层撰写',exact:true}).click()
  await expect(step(page,'参考专利')).toHaveAttribute('aria-current','step')
  await step(page,'分层与上位概括').click()
  await expect(action(page,'手动撰写分层稿')).toBeDisabled()
  await expect(action(page,'分层撰写')).toHaveAttribute('aria-current','page')
  await expect(step(page,'正文与导出')).toBeDisabled()
  await action(page,'基础通式').click()
  await step(page,'取代基核对').click()
  await openDraftAction(page,'稿件审核')
  await expect(page.getByText('本人已确认',{exact:true})).toBeVisible()
  const [baseWord]=await Promise.all([page.waitForEvent('download'),page.getByRole('link',{name:/^导出.*Word$/}).click()])
  await baseWord.saveAs(testInfo.outputPath('基础稿回读.docx'))
  await page.getByRole('button',{name:'进入分层撰写',exact:true}).click()
  await expect(step(page,'参考专利')).toHaveAttribute('aria-current','step')
  await step(page,'分层与上位概括').click()
  await expect(action(page,'手动撰写分层稿')).toBeDisabled()
  await expect(page.getByRole('button',{name:'AI 生成分层稿',exact:true})).toHaveCount(0)
  await expect(page.getByText('更多撰写操作',{exact:true})).toHaveCount(0)
  await expect(page.getByLabel('粘贴建议 JSON')).toBeHidden()
  await expect(page.getByRole('button',{name:'编辑分层稿'})).toBeHidden()

  const casePdf=pdf(['Claim 1. Reserve observed combinations in a dependent claim. 2. A compound of claim 1, wherein X1 is N.', null])
  const supportPdf=pdf(['Synthetic project cover sheet.', 'Example 4 - CCc1ccnc(Cl)c1. Chlorine and ethyl at the proposed positions.'])
  await step(page,'参考专利').click()
  await expect(action(page,'上传参考专利')).toBeVisible()
  await upload(page,{title:'合成参考案例',kind:'case',buffer:casePdf,excerpt:'Reserve observed combinations',wrongFile:true})
  await expect(page.getByLabel('人工指导（选填）')).toHaveCount(0)
  await expect(page.getByText('以下原件页缺少可检索文字')).toBeVisible()
  await page.getByRole('button',{name:'补录第 2 页',exact:true}).click()
  const evidence=page.getByRole('dialog',{name:'录入原件证据'})
  await expect(evidence.getByLabel('原件页码')).toHaveValue('2')
  await evidence.getByRole('combobox',{name:'类型',exact:true}).selectOption('figure')
  await evidence.getByLabel('条款、实施例或图号').fill('合成图式')
  await evidence.getByLabel('摘录或图式说明').fill('原件第 2 页的合成图式登记。')
  await evidence.getByRole('button',{name:'保存证据',exact:true}).click()
  const figure=page.locator('.evidence-item').filter({hasText:'合成图式'})
  await expect(figure.getByRole('link',{name:'原件第 2 页'})).toBeVisible()
  await figure.getByRole('checkbox').check()
  await page.screenshot({path:testInfo.outputPath('layer-materials.png')})
  await upload(page,{title:'合成本案支持',kind:'support',buffer:supportPdf,excerpt:'Chlorine and ethyl'})

  const prompt=page.getByLabel('WorkBuddy 提示词')
  const openAudit=async()=>{
    await openOpinions(page)
    await page.getByLabel('审核任务').selectOption('layering')
    await page.getByRole('button',{name:'生成审核资料',exact:true}).click()
    await expect(prompt).toBeVisible()
  }
  const openLayering=async()=>{
    await action(page,'分层撰写').click()
    await step(page,'分层与上位概括').click()
  }
  await openAudit()
  const payload=JSON.parse((await prompt.inputValue()).split('\n').slice(1).join('\n'))
  const caseRef=payload.evidence.find(item=>item.kind==='case'&&item.page===1)
  const figureRef=payload.evidence.find(item=>item.kind==='case'&&item.page===2)
  const supportRef=payload.evidence.find(item=>item.kind==='support')
  expect([caseRef.page,supportRef.page]).toEqual([1,2])
  const field=page.getByLabel('粘贴建议 JSON')
  const submit=page.getByRole('button',{name:'导入审核意见',exact:true})
  await field.fill('{"suggestions":')
  await submit.click()
  await expect(page.getByRole('alert').filter({hasText:'建议 JSON 格式有误'})).toBeVisible()
  const group=payload.rule_groups[0]
  const edit={group:group.name,add:[['Cl[*:1]','CC[*:2]']]}
  const layers=[
    {parent_layer:0,combinations:{[group.name]:group.combination_examples},text:'保留实测三组组合。',evidence_ids:[caseRef.id]},
    {parent_layer:1,restrict:{R1:['F[*:1]']},text:'再限定 R1 为氟。',evidence_ids:[figureRef.id]},
  ]
  const advice={severity:'info',text:PROPOSAL,claim_id:'C1',site:'式（I-1）的 R1、R2 整组限定',
    evidence_ids:[caseRef.id,figureRef.id,supportRef.id],layering:{edits:[edit],layers}}
  await field.fill(JSON.stringify({suggestions:[{...advice,text:'缺本案支持的试算建议。',evidence_ids:[caseRef.id,figureRef.id]}]}))
  await submit.click()
  await expect(page.locator('.opinion').getByText('缺本案支持的试算建议。',{exact:true})).toBeVisible()
  await openLayering()
  await expect(page.getByText('缺本案支持页。', {exact:false})).toBeVisible()
  await expect(page.getByRole('button',{name:'采纳并保存分层稿',exact:true})).toBeDisabled()
  await openAudit()
  await field.fill(JSON.stringify({suggestions:[advice]}))
  await submit.click()
  await expect(page.locator('.opinion').getByText(PROPOSAL,{exact:true})).toBeVisible()
  const [previewResponse]=await Promise.all([
    page.waitForResponse(response=>response.url().endsWith('/preview')&&response.ok()),openLayering(),
  ])
  const preview=await previewResponse.json()
  await expect(page.getByLabel('选择建议',{exact:true})).toHaveCount(0)
  expect(preview.gaps).toEqual([])
  const [independent,dependent,narrower]=preview.result.claim_ranges
  expect(independent.structures).toEqual([...ORIGINAL,ADDITION].sort())
  expect(dependent.structures).toEqual([...ORIGINAL].sort())
  expect(dependent.relation).toBe('subset')
  expect(dependent.parent_excluded_smiles).toEqual([ADDITION])
  const fluorinated=ORIGINAL.filter(smiles=>smiles.includes('F')).sort()
  const chlorinated=ORIGINAL.filter(smiles=>smiles.includes('Cl'))
  expect(narrower.structures).toEqual(fluorinated)
  expect(narrower.parent).toBe(dependent.claim_id)
  expect(narrower.parent_excluded_smiles).toEqual(chlorinated)
  expect(preview.comparison.claims.map(({added,retained,removed})=>({added,retained,removed}))).toEqual([
    {added:[ADDITION],retained:[...ORIGINAL].sort(),removed:[]},
    {added:[],retained:[...ORIGINAL].sort(),removed:[]},
    {added:[],retained:fluorinated,removed:chlorinated},
  ])
  const cards=page.locator('.layer-advice .layer-claim')
  const resultSummary=page.getByText('分层结果',{exact:true})
  await expect(resultSummary).toBeVisible()
  await expect(cards.first()).toBeHidden()
  await resultSummary.click()
  await expect(cards.first()).toBeVisible()
  await expect(cards.nth(0)).toContainText('改前 3 个 → 改后 4 个')
  await expect(cards.nth(1)).toContainText('3 个结构 · 母项的真子集')
  await expect(cards.nth(2)).toContainText('2 个结构 · 母项的真子集')
  await expect(cards.nth(0).getByText('移除 0',{exact:true})).toHaveCount(0)
  await expect(cards.nth(2).getByText('移除 1',{exact:true})).toHaveCount(0)
  await expect(cards.nth(2).getByText('相对母项排除 1 个',{exact:true})).toBeVisible()
  await expect(cards.nth(0).getByText(ADDITION,{exact:true})).toBeHidden()
  await cards.nth(0).getByText('新增 1',{exact:true}).click()
  await expect(cards.nth(0).getByText(ADDITION,{exact:true})).toBeVisible()
  await cards.nth(1).getByText('范围未变，保留 3 个结构',{exact:true}).click()
  for(const smiles of ORIGINAL) await expect(cards.nth(1).getByText(smiles,{exact:true})).toBeVisible()

  const wholeDraft=page.locator('.layer-advice .layer-draft-paper')
  const showDraft=page.getByText('权利要求正文与结构图',{exact:true})
  await expect(wholeDraft.locator('.draft-formula').first()).toBeVisible()
  await expect(wholeDraft.locator('p').filter({hasText:/R1选自氟或氯。/}).first()).toBeVisible()
  await expect(wholeDraft.locator('p').filter({hasText:/R2选自甲基或乙基。/}).first()).toBeVisible()
  // Only claim 2 excludes the chlorine/ethyl pair. Claims 1 and 3 are Cartesian.
  const claims=(await wholeDraft.innerText()).split(/(?=^[123]\. )/m)
  expect(claims).toHaveLength(3)
  expect(claims[0]).not.toContain('组内各项同时满足')
  expect(claims[1]).toContain('每组内各项同时满足。')
  expect(claims[1]).toContain('1）R1为氟，R2选自甲基或乙基。')
  expect(claims[1]).toContain('2）R1为氯，R2为甲基。')
  expect(claims[1]).not.toContain('R1为氯，R2为乙基')
  expect(claims[2]).not.toContain('组内各项同时满足')
  await showDraft.click()
  await expect(wholeDraft).toBeHidden()
  await showDraft.click()
  await expect(wholeDraft).toBeVisible()

  const general=page.locator('.layer-advice .layer-general-references')
  await general.locator('summary').first().click()
  const support=general.getByRole('link',{name:'原件第 2 页'})
  const caseLink=cards.nth(1).getByRole('link',{name:'原件第 1 页'})
  const figureLink=cards.nth(2).getByRole('link',{name:'原件第 2 页'})
  await expect(cards.nth(1).getByRole('link')).toHaveCount(1)
  await expect(cards.nth(2).getByRole('link')).toHaveCount(1)
  await expect(general.getByRole('link')).toHaveCount(1)
  await cards.nth(1).getByText('查看原文摘录',{exact:true}).click()
  await expect(cards.nth(1).getByText(/Reserve observed combinations/)).toBeVisible()
  for (const [link,index,source] of [[caseLink,1,casePdf],[figureLink,2,casePdf],[support,2,supportPdf]]) {
    const href=await link.getAttribute('href')
    expect(href).toMatch(new RegExp('/original#page='+index+'$'))
    const path=href.split('#')[0]
    const [original]=await Promise.all([
      page.context().waitForEvent('response',{predicate:response=>new URL(response.url()).pathname===path&&response.ok()}),
      link.click(),
    ])
    expect(original.headers()['content-type']).toContain('application/pdf')
    expect(await (await page.request.get(path)).body()).toEqual(source)
    const opened=page.context().pages().find(tab=>tab!==page&&tab.url().includes(path))
    if (process.env.MARKUSH_STAGE2_OUTPUT) expect(opened).toBeDefined()
    if (opened) {
      expect(opened.url()).toContain('#page='+index)
      const name=(source===casePdf?'参考案例':'本案依据')+'第'+index+'页.png'
      await opened.screenshot({path:testInfo.outputPath(name)})
      await opened.close()
    }
  }
  await page.evaluate(()=>window.scrollTo(0,0))
  await page.screenshot({path:testInfo.outputPath('layer-preview.png')})
  await page.getByRole('button',{name:'采纳并保存分层稿',exact:true}).click()
  const adoption=page.getByRole('dialog',{name:'采纳并保存分层草稿'})
  await adoption.getByLabel('采纳理由').fill('参考案例第 1 页提供分层写法，本案实施例 4 在原件第 2 页记载新增氯和乙基组合。')
  await adoption.getByRole('button',{name:'保存分层草稿',exact:true}).click()
  await expect(resultSummary).toBeVisible()
  await expect(page.locator('.layer-claim').first()).toBeHidden()
  await expect(page.getByRole('button',{name:'编辑分层稿',exact:true})).toBeVisible()
  await expect(page.locator('.layer-draft-paper')).toBeVisible()
  await expect(page.getByText('待确认',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  await expect(page.getByLabel('复核说明（选填）')).toHaveValue('')
  await page.getByRole('button',{name:'确认版本',exact:true}).click()
  await expect(page.getByText('本人已确认',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'导入新批次',exact:true})).toHaveCount(0)
  await expect(action(page,'进入现有技术对照')).toHaveCount(0)
  await step(page,'分层稿正文与导出').click()
  await expect(page.getByRole('heading',{name:'分层稿正文与导出'})).toBeVisible()
  await expect(page.locator('.layer-draft-paper')).toBeVisible()
  const link=page.getByRole('link',{name:'导出分层稿 Word'})
  const {project}=await (await page.request.get(root)).json()
  await expect(link).toHaveAttribute('href',root+'/revisions/'+project.head_id+'/word?chemdraw=true&image_fallback=true')
  await page.screenshot({path:testInfo.outputPath('layer-export.png')})
  const download=await downloadWord(page,link)
  expect(download.suggestedFilename()).toMatch(/\.docx$/)
  await download.saveAs(testInfo.outputPath('合成吡啶分层权利要求草稿.docx'))
  if (process.env.MARKUSH_STAGE2_OUTPUT) {
    await download.saveAs(join(process.env.MARKUSH_STAGE2_OUTPUT,'合成吡啶分层权利要求草稿.docx'))
  }
  await step(page,'分层与上位概括').click()
  await expect(resultSummary).toBeVisible()
  await page.screenshot({path:testInfo.outputPath('stage-02.png'),fullPage:true})
  await action(page,'版本记录').click()
  await page.getByRole('button',{name:/基础稿 · .*第 2 版 已确认/}).click()
  await expect(page.getByRole('heading',{name:'基础马库什权利要求草稿',exact:true})).toBeVisible()
  await page.getByRole('button',{name:'返回当前稿',exact:true}).click()
  await expect(resultSummary).toBeVisible()
  await action(page,'版本记录').click()
  await page.getByRole('button',{name:/分层权利要求草稿/}).click()
  await expect(resultSummary).toBeVisible()
  await expect(page.locator('.layer-claim')).toHaveCount(3)
  await page.reload()
  await expect(resultSummary).toBeVisible()
  await expect(page.locator('.layer-claim').first()).toBeHidden()
  await resultSummary.click()
  await expect(page.locator('.layer-claim').nth(1).getByRole('link',{name:'原件第 1 页'})).toBeVisible()
  await expect(page.locator('.layer-claim').nth(2).getByRole('link',{name:'原件第 2 页'})).toBeVisible()
  expect(errors).toEqual([])
})

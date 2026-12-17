import { test, expect } from '@playwright/test'
import { join } from 'node:path'
import { pdf } from './fixtures/pdf.js'

test.use({actionTimeout:12000})
const headers={'X-Markush-Request':'1'}
const original=['Cc1ccnc(F)c1','CCc1ccnc(F)c1','Cc1ccnc(Cl)c1']
const disclosed='CCc1ccnc(Cl)c1'

async function post(page,path,data) {
  const response=await page.request.post(path,{headers,data})
  expect(response.ok(),await response.text()).toBeTruthy()
  return response.json()
}

async function waitJob(page,root,id) {
  await expect.poll(async()=> (await (await page.request.get(root+'/jobs/'+id)).json()).status).toBe('done')
}

async function seedDocument(page,root,kind,title,body) {
  const response=await page.request.post(root+'/documents',{
    headers,multipart:{kind,title,file:{name:'synthetic.pdf',mimeType:'application/pdf',buffer:pdf([body])}},
  })
  expect(response.ok(),await response.text()).toBeTruthy()
  const doc=await response.json()
  await waitJob(page,root,doc.job_id)
  const evidence=await (await page.request.get(root+'/documents/'+doc.document_id+'/evidence')).json()
  return {doc:doc.document_id,evidence:evidence[0].id}
}

async function layeredProject(page) {
  await page.goto('/')
  await page.getByLabel('账号',{exact:true}).fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('button',{name:'新建项目',exact:true}).first()).toBeVisible()
  const {id}=await post(page,'/api/projects',{name:'合成吡啶现有技术验收'})
  const root='/api/projects/'+id
  const {batch_id}=await post(page,root+'/demo')
  const assignments={'1':['F[*:1]','C[*:2]'],'2':['F[*:1]','CC[*:2]'],'3':['Cl[*:1]','C[*:2]']}
  const group={name:'内部测试组名',core:'[*:1]c1nccc([*:2])c1',assignments}
  const base=await post(page,root+'/revisions',{stage:1,title:'合成基础稿',batch_id,groups:[group],write_combination_limits:true})
  await waitJob(page,root,base.job_id)
  await post(page,root+'/revisions/'+base.revision_id+'/review',{})
  const source=await seedDocument(page,root,'case','合成参考案例','Claim 1. A layered structure rule.')
  const support=await seedDocument(page,root,'support','合成本案支持','Example 1. An expanded combination.')
  const other=await seedDocument(page,root,'prior','本次未指定材料','Example 19. Outside the comparison.')
  await post(page,root+'/documents/'+other.doc+'/evidence',{
    page:1,section:'example',label:'未指定的实施例',excerpt:'Synthetic original retained structure.',smiles:'Fc1nccc(C)c1',
  })
  await seedDocument(page,root,'prior','合成文字通式材料','Claim 10. An open textual genus.')
  const observed=Object.values(assignments)
  const layered=await post(page,root+'/revisions',{
    stage:2,title:'已核对合成分层稿',batch_id,parent_id:base.revision_id,
    groups:[{...group,combinations:[...observed,['Cl[*:1]','CC[*:2]']]}],
    claims:[{id:'C1'},{id:'C2',parent:'C1',combinations:{[group.name]:observed}}],
    case_evidence_ids:[source.evidence],support_evidence_ids:[support.evidence],reason:'合成分层验收。',
  })
  await waitJob(page,root,layered.job_id)
  await post(page,root+'/revisions/'+layered.revision_id+'/review',{note:'合成案例试验。'})
  await page.reload()
  await page.getByRole('button',{name:'切换项目',exact:true}).click()
  await page.getByRole('dialog',{name:'切换项目'}).getByRole('button',{name:/合成吡啶现有技术验收/}).click()
  await expect(page.getByRole('heading',{name:'合成吡啶现有技术验收'})).toBeVisible()
  await page.getByRole('button',{name:'项目管理',exact:true}).click()
  await page.getByRole('button',{name:'现有技术对照',exact:true}).click()
}

test('Stage 3 · 指定原件、命中回查、试算修订和导出',async({page},testInfo)=>{
  const errors=[]
  page.on('pageerror',error=>errors.push(error.message))
  await layeredProject(page)
  await page.getByText('准备现有技术材料',{exact:false}).click()
  await page.getByRole('button',{name:'上传 PDF',exact:true}).click()
  const upload=page.getByRole('dialog',{name:'上传现有技术 PDF'})
  await expect(upload.getByLabel('材料标题',{exact:true})).toHaveCount(0)
  await upload.getByLabel('公开号',{exact:true}).fill('SYN-PA-01')
  await upload.getByLabel('公开日',{exact:true}).fill('2020-01-01')
  const source=pdf(['Claim 1. A pyridine disclosure.','Example 4. CCc1ccnc(Cl)c1 is the explicit compound.'])
  await upload.getByLabel('PDF 文件').setInputFiles({name:'合成对比原件.pdf',mimeType:'application/pdf',buffer:source})
  await upload.getByRole('button',{name:'上传并解析',exact:true}).click()
  await expect(page.locator('.evidence-item').filter({hasText:'explicit compound'})).toBeVisible({timeout:12000})
  await page.getByRole('button',{name:'录入结构证据',exact:true}).click()
  const evidence=page.getByRole('dialog',{name:'录入原件证据'})
  await evidence.getByLabel('原件页码',{exact:true}).fill('2')
  await evidence.getByRole('combobox',{name:'类型',exact:true}).selectOption('example')
  await evidence.getByLabel('条款、实施例或图号',{exact:true}).fill('已核对实施例 4')
  await evidence.getByLabel('摘录或图式说明',{exact:true}).fill('已人工核对第 2 页所示合成结构。')
  const smiles=evidence.getByRole('textbox',{name:'已确认的具体结构 SMILES'})
  const record=evidence.getByRole('button',{name:'保存证据',exact:true})
  await smiles.fill('invalid')
  await record.click()
  await expect(evidence.getByRole('alert')).toHaveText('请填写可确认为具体结构的 SMILES。')
  await smiles.fill(disclosed)
  await record.click()
  await expect(evidence).toBeHidden()
  await expect(page.locator('.evidence-item').filter({hasText:'已核对实施例 4'})).toBeVisible()

  await page.getByRole('checkbox',{name:/合成对比原件/}).check()
  await page.getByRole('checkbox',{name:/合成文字通式材料/}).check()
  await page.getByRole('button',{name:'开始对照',exact:true}).click()
  const results=page.locator('.prior-result')
  await expect(results).toHaveCount(4)
  await expect(results.filter({hasText:'合成对比原件'}).first()).toContainText('改前明确命中 1 条')
  await expect(results.filter({hasText:'合成文字通式材料'}).first()).toContainText('待人工核查')
  await expect(results.filter({hasText:'本次未指定材料'})).toHaveCount(0)
  const link=results.getByRole('link',{name:/已核对实施例 4 · 原件第 2 页/})
  const href=await link.getAttribute('href')
  expect(href).toMatch(/\/original#page=2$/)
  const path=href.split('#')[0]
  const [originalResponse]=await Promise.all([
    page.context().waitForEvent('response',{predicate:response=>new URL(response.url()).pathname===path&&response.ok()}),
    link.click(),
  ])
  expect(originalResponse.headers()['content-type']).toContain('application/pdf')
  expect(await (await page.request.get(path)).body()).toEqual(source)
  const originalTab=page.context().pages().find(tab=>tab!==page&&tab.url().includes(path))
  if (process.env.MARKUSH_STAGE3_OUTPUT) expect(originalTab).toBeDefined()
  if (originalTab) {
    expect(originalTab.url()).toContain('#page=2')
    await originalTab.close()
  }

  await page.getByRole('checkbox',{name:'排除 '+disclosed,exact:true}).check()
  const preview=page.getByRole('button',{name:'试算修订范围',exact:true})
  await preview.click()
  await expect(page.getByText('3 个结构 · 与母项范围相同',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'保存修订稿',exact:true})).toBeDisabled()
  await page.getByText('进一步限定从属项 2',{exact:true}).click()
  await page.getByRole('checkbox',{name:/保留输入编号 3/}).uncheck()
  const [response]=await Promise.all([page.waitForResponse(item=>item.url().endsWith('/prior-art/preview')&&item.ok()),preview.click()])
  const revised=await response.json()
  expect(revised.ranges[0].structures).toEqual([...original].sort())
  expect(revised.ranges[1].structures).toEqual(original.slice(0,2).sort())
  expect(revised.comparison.removed).toEqual([disclosed])
  expect(revised.comparison.added).toEqual([])
  await expect(page.getByText('2 个结构 · 母项的真子集',{exact:true})).toBeVisible()

  await page.getByRole('button',{name:'保存修订稿',exact:true}).click()
  await page.getByLabel('修订理由',{exact:true}).fill('依据合成对比原件第 2 页移除命中结构，从属项仅保留两个氟代组合。')
  await page.getByRole('button',{name:'保存版本',exact:true}).click()
  await expect(page.getByRole('heading',{name:'已保存的对照结果'})).toBeVisible()
  await expect(page.getByText('待 IP 确认',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  await page.getByLabel('IP 复核依据',{exact:true}).fill('合成验收中已逐项核对明确命中、未录入结构和文字边界。')
  await page.getByRole('button',{name:'确认版本',exact:true}).click()
  await expect(page.getByText('IP 已确认',{exact:true})).toBeVisible()
  const filename='合成吡啶现有技术修订草稿.docx'
  const [download]=await Promise.all([page.waitForEvent('download'),page.getByRole('link',{name:'导出 Word'}).click()])
  await download.saveAs(testInfo.outputPath(filename))
  if (process.env.MARKUSH_STAGE3_OUTPUT) await download.saveAs(join(process.env.MARKUSH_STAGE3_OUTPUT,filename))
  await page.screenshot({path:testInfo.outputPath('stage-03.png'),fullPage:true})
  const wordPath=await page.getByRole('link',{name:'导出 Word'}).getAttribute('href')
  expect(wordPath).toMatch(/\/word\?chemdraw=true&image_fallback=true$/)
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/正文与导出/}).click()
  await expect(page.locator('.layer-draft-paper')).toBeVisible()
  await expect(page.getByRole('link',{name:'导出 Word'})).toHaveAttribute('href',wordPath)
  await page.getByRole('button',{name:'项目管理',exact:true}).click()
  await page.getByRole('button',{name:'全部版本记录',exact:true}).click()
  await page.getByRole('button',{name:/现有技术对照修订稿/}).click()
  await expect(page.getByRole('heading',{name:'已保存的对照结果'})).toBeVisible()
  expect(errors).toEqual([])
})

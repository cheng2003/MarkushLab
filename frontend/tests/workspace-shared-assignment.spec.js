import {expect, test} from '@playwright/test'
import {openProject, openScaffold, waitJob} from './fixtures/project.js'
import {importBatch,recognizeFormula} from './fixtures/workspace-import.js'

const button = (scope,name) => scope.getByRole('button',{name,exact:true})

async function openSeries(page,title,rows,groupCount=1) {
  const root = '/api/projects/'+await openProject(page,title)
  const file = {name:'symmetric.csv',mimeType:'text/csv',
    buffer:Buffer.from(['id,SMILES',...rows.map((s,i)=>'M'+i+','+s)].join('\n'))}
  const upload = await page.request.post(root+'/imports?auto_draft=false',{
    headers:{'X-Markush-Request':'1'},multipart:{file},
  })
  expect(upload.ok()).toBeTruthy()
  const {job_id} = await upload.json()
  await waitJob(page,root,job_id)
  await page.reload()
  await openScaffold(page)
  await button(page,'自定义通式并批量提取取代基').click()
  const modal = page.getByRole('dialog',{name:'自定义通式并批量提取取代基'})
  await modal.getByLabel('整批通式 SMILES').fill('Fc1c([*:1])cc([*:3])cc1[*:2]')
  const report = page.waitForResponse(r=>r.url().endsWith('/drawing/assist')&&r.ok())
  await button(modal,'预览匹配结果').click()
  const group = modal.getByRole('region',{name:'共同位置归属'})
  const result = await (await report).json()
  expect(result.selections).toEqual([])
  await expect(group).toHaveCount(groupCount)
  await expect(group.first()).toBeVisible()
  async function preview(){
    const response = page.waitForResponse(r=>r.url().endsWith('/drawing/preview')&&r.ok())
    await modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/}).click()
    const request = (await response).request().postDataJSON()
    expect((await (await page.request.get(root)).json()).project.head_id).toBeNull()
    return request
  }
  return {group,preview,result,modal}
}

test('同名桥连系列按代表编号和两侧实际取值辨认，不串组',async({page})=>{
  const {group,result}=await openSeries(page,'两组桥连归属',
    ['Fc1c2cc(CCO2)cc1Cl','Fc1c2cc(CCO2)cc1Br','Fc1c2cc(CCCO2)cc1N','Fc1c2cc(CCCO2)cc1O'],2)
  const examples=[]
  for(const q of result.shared){
    const sample=q.ids[0]
    const panel=group.filter({hasText:'代表编号 '+sample})
    await expect(panel).toBeVisible()
    const sides=panel.locator('.drawing-shared-actions>div')
    await expect(sides).toHaveCount(2)
    for(const [index,c] of q.choices.entries()){
      const side=sides.nth(index)
      const figures = side.locator('.drawing-term img')
      await expect(figures).toHaveCount(2)
      for (const figure of await figures.all()) {
        await figure.scrollIntoViewIfNeeded()
        await expect(figure).toBeVisible()
        await expect.poll(() => figure.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0)
      }
      const terms = await figures.evaluateAll((images) =>
        images.map((img) => new URL(img.src).searchParams.get('smiles')),
      )
      const bridge=terms.find(t=>t.includes('[*:3]'))
      expect(bridge).toContain('[*:'+c.label.slice(1)+']')
      expect(bridge.match(/C/g)).toHaveLength(['M0', 'M1'].includes(sample) ? 2 : 3)
      const other = terms.find((value) => value !== bridge)
      expect(other).toContain({ M0: 'Cl', M1: 'Br', M2: 'N', M3: 'O' }[sample])
      expect(terms).toHaveLength(2)
      if(!index)examples.push(bridge)
    }
  }
  expect(new Set(examples).size).toBe(2)
})

test('归属未核完在预览与保存后仍保留待分配状态',async({page},info)=>{
  const mapped='NC(F)([F:99])'+'C(F)(F)'.repeat(3)+'COCCC#N'
  const {issues}=await importBatch(page,info,[mapped,mapped.replace('[F:99]','F')])
  await button(page,'导入或粘贴通式').click()
  await recognizeFormula(page,'NC([*:1])([*:2])C([*:3])([*:4])C([*:5])([*:6])C([*:7])([*:8])COCC([*:9])C#N')
  await button(page,'预览匹配结果').click()
  await button(page,'全部工具').click()
  await expect(page.locator('.drawing-totals').first()).toContainText('归属未核完 1')
  const create=page.getByRole('button',{name:/^批量提取取代基并建稿/})
  if(!await create.isVisible())await button(page,'检查保存影响').click()
  await create.click()
  await expect(page.locator('.ws-table tbody tr').first()).toContainText('归属未核完')
  await expect(page.locator('[data-state="unassigned"]')).toContainText('归属未核完 1')
  await button(page,'异常与待核对 1').click()
  await expect(page.locator('.ws-table tbody tr')).toContainText('归属未核完')
  expect(issues).toEqual([])
})

test('三位置桥连系列只问一次，点选后只填入预览',async({page})=>{
  const bridges=['CC','CCC','CCCC','CCN','CCOC','COCC','CCCOC','CCNC','COCCC','CCNCC','CCS','CC']
  const {group,preview,result}=await openSeries(page,'桥连片段位置',bridges.map(s=>'Fc1c2cc('+s+'O2)cc1N'))
  expect(result.question_count).toBe(1)
  await expect(group).toContainText('11 类，12 条待选')
  await button(group,'氨基归 R1 · 填入 12 条').click()
  await expect(group).toHaveCount(0)
  const applied=await preview()
  expect(applied.selections).toEqual(result.shared[0].choices.find(c=>c.label==='R1').picks)
  expect(applied.learned_ids).toHaveLength(12)
  expect(applied.manual_ids??[]).toEqual([])
})

test('明确指定例外后只填入其余编号，整稿范围重新检查',async({page})=>{
  const {group,preview,result,modal}=await openSeries(page,'位置例外与范围',
    ['Fc1c(Cl)cc(O)cc1N','Fc1c(C)cc(C)cc1N','Fc1c(Br)cc(O)cc1N'])
  await expect(group).toContainText('清单外结构')
  const other=result.shared[0].choices.find(c=>c.label==='R2').picks.find(p=>p.ids.includes('M0'))
  const panel=modal.locator('details.drawing-family').filter({hasText:/^第 1 类/})
  if(!await panel.evaluate(item=>item.open))await panel.locator('summary').first().click()
  await button(panel,'采用拆分方式 '+other.option.slice(1)+'（1 条）').click()
  await expect(group).toContainText('请以重新检查的整稿结果为准')
  await button(group,'氨基归 R1 · 填入 2 条').click()
  const applied=await preview()
  expect(applied.learned_ids.sort()).toEqual(['M1','M2'])
  expect(applied.manual_ids).toEqual(['M0'])
  expect(applied.selections).toContainEqual(other)
})

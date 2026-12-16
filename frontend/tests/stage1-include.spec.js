import { expect, test } from '@playwright/test'

const headers = {'X-Markush-Request':'1'}
const button = (scope, name) => scope.getByRole('button',{name,exact:true})

async function openCore(page, title, rows, groups) {
  await page.goto('/')
  await page.getByLabel('账号',{exact:true}).fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await button(page,'新建项目').last().click()
  await page.getByLabel('项目名称',{exact:true}).fill(title)
  await button(page,'创建项目').click()
  await expect(page.getByRole('heading',{name:title,exact:true})).toBeVisible()
  const project = await page.getByRole('option',{name:title,exact:true}).getAttribute('data-project')
  const root = '/api/projects/'+project
  const csv = ['id,SMILES',...rows].join('\n')
  const uploaded = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'unassigned.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
  }}})
  expect(uploaded.ok()).toBeTruthy()
  const {batch_id} = await uploaded.json()
  const saved = await page.request.post(root+'/revisions',{headers,data:{stage:1,batch_id,title,groups}})
  expect(saved.status()).toBe(202)
  const {revision_id} = await saved.json()
  const read = async id => {
    let detail
    await expect.poll(async()=>{
      detail = await (await page.request.get(root+'/revisions/'+id)).json()
      return detail.job?.status
    }).toBe('done')
    return detail
  }
  const original = await read(revision_id)
  const checkUnchanged = async () => {
    const state = await (await page.request.get(root)).json()
    expect(state.project.head_id).toBe(revision_id)
    expect((await read(revision_id)).revision.data.groups).toEqual(original.revision.data.groups)
  }
  await page.reload()
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.locator('.draft-formula img').first().click()
  const editor = page.getByRole('dialog',{name:/编辑结构 · 式/})
  const decision = page.getByRole('dialog',{name:'核对母核变化'})
  const apply = async (name, choice, previewId) => {
    const submitted = page.waitForResponse(r=>r.url().endsWith(root+'/revisions/'+revision_id+'/core/apply')
      && r.request().method()==='POST')
    await button(decision,name).click()
    const response = await submitted
    expect(response.request().postDataJSON()).toMatchObject({confirmed:true,choice})
    if (previewId) expect(response.request().postDataJSON().preview_id).toBe(previewId)
    expect(response.status()).toBe(202)
    const child = (await response.json()).revision_id
    await expect(editor).toHaveCount(0)
    expect(child).not.toBe(revision_id)
    expect((await read(revision_id)).revision.data.groups).toEqual(original.revision.data.groups)
    return read(child)
  }
  return {editor,decision,checkUnchanged,apply}
}

test('本组已全部回拼时可重算补入，排除其他组成员并保留不匹配的行', async ({page})=>{
  const {editor,decision,checkUnchanged,apply} = await openCore(page,'重算已保存通式补入分子',[
    'A,N#Cc1ccc(F)cc1','B,N#Cc1ccc(Cl)cc1','C,N#Cc1ccc(Br)cc1','D,CCO',
  ],[
    {name:'G',core:'N#Cc1ccc([*:12])cc1',assignments:{A:['F[*:12]']}},
    {name:'固定',core:'N#Cc1ccc(Br)cc1',assignments:{C:[]}},
  ])
  await button(editor,'重算已保存的图').click()
  await expect(decision).toContainText('本批有 2 条未归组')
  await expect(decision).toContainText('回拼一致 2 → 3 / 4')
  await expect(button(decision,'保存重算结果')).toHaveCount(0)
  await decision.getByText('可补入的编号（1）',{exact:true}).click()
  await expect(decision.locator('details[open]')).toHaveText('可补入的编号（1）B')
  await decision.getByText('暂不补入的编号及原因（1）',{exact:true}).click()
  await expect(decision.getByText(/^D · /)).toBeVisible()
  await checkUnchanged()
  const result = await apply('确认补入 1 条并保存','include_unassigned')
  const [expanded,fixed] = result.revision.data.groups
  expect(Object.keys(expanded.assignments).sort()).toEqual(['A','B'])
  expect(fixed.assignments).toEqual({C:[]})
  expect(result.job.result.unassigned_ids).toEqual(['D'])
})

for (const expand of [false,true]) {
  const title = expand ? '画布改图后勾选补入，预览和保存使用同一方案' : '画布改图默认仅重拆当前组，不自动纳入其他分子'
  test(title, async ({page})=>{
    const {editor,decision,checkUnchanged,apply} = await openCore(page,title,[
      'A,COc1ncc(F)cc1Cl','B,COc1ncc(Br)cc1C','C,COc1ncc(OC)cc1C#N',
    ],[{name:'G',core:'COc1ncc([*:5])cc1Cl',assignments:{A:['F[*:5]']}}])
    const save = button(editor,'保存并重新核算')
    await expect(save).toBeEnabled({timeout:30000})
    await button(editor,'通过 SMILES 载入结构').click()
    await editor.getByLabel('结构 SMILES').fill('COc1ncc([*:5])cc1[*:8]')
    await button(editor,'载入画布').click()
    await save.click()
    const include = decision.getByRole('checkbox',{name:'同时补入 2 条未归组分子'})
    await expect(include).not.toBeChecked()
    await expect(decision).toContainText('回拼一致 1 → 1 / 3')
    await include.check()
    await expect(decision).toContainText('回拼一致 1 → 3 / 3')
    await expect(decision).toContainText('发现额外结构示例')
    await expect(decision.locator('img')).toHaveCount(1)
    await checkUnchanged()
    await button(decision,'返回画布').click()
    await checkUnchanged()
    await save.click()
    await expect(include).not.toBeChecked()
    if (expand) await include.check()
    const result = expand
      ? await apply('确认补入 2 条并保存','include_unassigned')
      : await apply('按画布保存待核对稿','strict')
    expect(Object.keys(result.revision.data.groups[0].assignments).sort()).toEqual(expand?['A','B','C']:['A'])
    expect(result.job.result.unassigned_ids).toEqual(expand?[]:['B','C'])
  })
}

test('双位切分按原画布分别试算环前环后，取消后只提交最后选择', async ({page})=>{
  const {editor,decision,checkUnchanged,apply} = await openCore(page,'按位置重算取代基',[
    'A,N#Cc1cc(Cl)cc(Nc2ccccc2C)c1','B,N#Cc1cc(Cl)cc(Nc2ccccc2F)c1',
  ],[{name:'G',core:'N#Cc1cc(Cl)cc([*:17])c1',assignments:{
    A:['Cc1ccccc1N[*:17]'],B:['Fc1ccccc1N[*:17]'],
  }}])
  async function recalculate(control) {
    const pending = page.waitForResponse(r=>r.url().endsWith('/core/preview')&&r.request().method()==='POST')
    await control.click()
    const response = await pending
    expect(response.ok()).toBe(true)
    return {request:response.request().postDataJSON(),plan:await response.json()}
  }
  const save = button(editor,'保存并重新核算')
  await expect(save).toBeEnabled({timeout:30000})
  await button(editor,'通过 SMILES 载入结构').click()
  await editor.getByLabel('结构 SMILES').fill('N#Cc1cc(Cl)cc([*:17][*:32])c1')
  await button(editor,'载入画布').click()
  const original = await recalculate(save)
  const options = decision.getByRole('group',{name:'按位置试算切法'})
  const pick = id=>button(options,original.plan.strict.position_choices.find(option=>option.id===id).title)
  await expect(options.getByRole('button',{pressed:true})).toHaveCount(0)
  await expect(decision).toContainText('回拼一致 2 → 0 / 2')
  const first = await recalculate(pick('after_first_ring'))
  await expect(pick('after_first_ring')).toHaveAttribute('aria-pressed','true')
  await expect(decision).toContainText('回拼一致 2 → 2 / 2')
  const cancelled = await recalculate(button(options,'取消选择，暂不切分'))
  await expect(decision).toContainText('回拼一致 2 → 0 / 2')
  const final = await recalculate(pick('after_unit_1'))
  await expect(pick('after_unit_1')).toHaveAttribute('aria-pressed','true')
  expect([first,cancelled,final].map(item=>item.request.position_strategy)).toEqual(['after_first_ring',null,'after_unit_1'])
  const trials = [original,first,cancelled,final]
  expect(new Set(trials.map(item=>item.plan.preview_id)).size).toBe(4)
  expect(new Set(trials.map(item=>item.request.replacement)).size).toBe(1)
  await checkUnchanged()
  const saved = await apply('按此切法保存','strict',final.plan.preview_id)
  expect(saved.job.result.verified_ids.slice().sort()).toEqual(['A','B'])
  for (const terms of Object.values(saved.revision.data.groups[0].assignments)) {
    expect(terms.find(term=>term.startsWith('R32='))).toContain('c1')
  }
})

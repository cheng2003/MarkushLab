import { test, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

async function openProject(page, name) {
  await page.goto('/')
  await page.getByLabel('账号', {exact:true}).fill('browser-test')
  await page.getByLabel('密码', {exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await page.getByRole('button', {name:'登录',exact:true}).click()
  await page.getByRole('button', {name:'新建项目',exact:true}).last().click()
  await page.getByLabel('项目名称', {exact:true}).fill(name)
  await page.getByRole('button', {name:'创建项目',exact:true}).click()
}

const fixturePath = filename => fileURLToPath(new URL('../../tests/fixtures/stage1/' + filename, import.meta.url))

async function openFullRules(page) {
  const button = page.getByRole('button', {name:'编辑完整规则', exact:true})
  if (!await button.isVisible()) await page.getByText('更多操作', {exact:true}).click()
  await button.click()
}

test('意见反馈读取失败后可以重试并看到已提交的反馈', async ({page}) => {
  await page.goto('/')
  await page.getByLabel('账号', {exact:true}).fill('browser-admin')
  await page.getByLabel('密码', {exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await page.getByRole('button', {name:'登录',exact:true}).click()
  const feedback = page.getByRole('button', {name:'意见反馈',exact:true})
  await feedback.click()
  const dialog = page.getByRole('dialog', {name:'意见反馈'})
  const text = '合成验证：反馈列表重试后应保留本条意见'
  await dialog.locator('textarea').fill(text)
  await dialog.getByRole('button', {name:'提交',exact:true}).click()
  await expect(dialog.getByText(text, {exact:true})).toBeVisible()
  await page.keyboard.press('Escape')

  const path = '**/api/feedback'
  const onFailure = route => route.fulfill({status:503})
  await page.route(path, onFailure)
  await feedback.click()
  await expect(dialog.getByRole('alert')).toContainText('暂时无法读取反馈。')
  await expect(dialog.getByText('还没有反馈。')).toHaveCount(0)
  await page.unroute(path, onFailure)
  await dialog.getByRole('button', {name:'重试',exact:true}).click()
  await expect(dialog.getByText(text, {exact:true})).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
})

async function uploadCsv(page, file) {
  const picker = page.waitForEvent('filechooser')
  await page.getByRole('button', {name:/^导入(?:分子|新批次)$/}).click()
  await (await picker).setFiles(file)
}

test('可在原项目加载时新建项目，并可确认删除已有草稿的项目', async ({page}) => {
  await openProject(page, '临时项目 A')
  await expect(page.getByRole('heading',{name:'临时项目 A',exact:true})).toBeVisible()
  const projectPicker = page.getByRole('option',{name:'临时项目 A'})
  const first = await projectPicker.getAttribute('data-project')
  const newProject = page.getByRole('button',{name:'新建项目',exact:true})
  const createDialog = page.getByRole('dialog',{name:'新建项目'})
  const create = createDialog.getByRole('button',{name:'创建项目',exact:true})
  await newProject.click()
  await createDialog.getByLabel('项目名称').fill('   ')
  await create.click()
  await expect(createDialog.getByRole('alert')).toHaveText('请输入项目名称。')
  await createDialog.getByLabel('项目名称').fill('临时项目 B')
  await create.click()
  await expect(page.getByRole('heading',{name:'临时项目 B',exact:true})).toBeVisible()

  let releaseDetails, detailsRequested
  const detailsWait = new Promise(resolve => { releaseDetails = resolve })
  const requested = new Promise(resolve => { detailsRequested = resolve })
  const detailPath = '**/api/projects/'+first
  await page.route(detailPath, async route => { detailsRequested(); await detailsWait; await route.continue() })
  await projectPicker.click()
  await requested
  try {
    await newProject.click()
    await expect(create).toBeEnabled()
    await createDialog.getByLabel('项目名称').fill('待删除的临时项目 C')
    await create.click()
    await expect(page.getByRole('heading',{name:'待删除的临时项目 C',exact:true})).toBeVisible()
  } finally {
    const oldDetail = page.waitForResponse(response => response.url().endsWith('/api/projects/'+first))
    releaseDetails()
    await oldDetail
    await page.unroute(detailPath)
  }

  const importer = page.getByRole('button',{name:'导入分子',exact:true})
  await expect(importer).toBeEnabled()
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible()
  await expect(importer).toHaveCount(0)
  await expect(page.getByRole('button',{name:'导入新批次',exact:true})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'项目成员',exact:true})).toBeVisible()
  const remove = page.getByRole('button',{name:'删除项目',exact:true})
  const deletion = page.getByRole('dialog',{name:'删除项目'})
  await remove.click()
  await expect(deletion).toContainText('待删除的临时项目 C')
  await deletion.getByRole('button',{name:'取消',exact:true}).click()
  await expect(page.getByRole('heading',{name:'待删除的临时项目 C',exact:true})).toBeVisible()
  await remove.click()
  await deletion.getByRole('button',{name:'确认删除',exact:true}).click()
  await expect(page.getByText('项目已删除。',{exact:true})).toBeVisible()
  await expect(page.getByRole('heading',{name:'临时项目 B',exact:true})).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading',{name:'临时项目 B',exact:true})).toBeVisible()
  await expect(projectPicker.getByRole('option',{name:'待删除的临时项目 C',exact:true})).toHaveCount(0)
})

test('浏览器中编辑结构、核算并导出草稿', async ({ page }, testInfo) => {
  const errors = []
  page.on('pageerror', error => { errors.push(error.message); console.error(error.stack) })
  await openProject(page, '合成案例 · 吡啶系列')
  await expect(page.getByRole('heading',{name:'合成案例 · 吡啶系列',exact:true})).toBeVisible()
  const nav = page.getByRole('navigation',{name:'项目工作台'})
  await expect(nav.getByRole('button')).toHaveText(['基础通式','分层撰写','版本记录'])
  await expect(page.getByRole('combobox',{name:'候选比较模型'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'加载合成样例',exact:true})).toHaveCount(0)
  await uploadCsv(page, {name:'synthetic-pyridines.csv',mimeType:'text/csv',
    buffer:Buffer.from('no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n')})
  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible({timeout:18000})
  await expect(page.getByRole('heading',{name:'候选骨架',exact:true})).toHaveCount(0)
  await expect(page.getByText('另有 0 个固定结构',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeEnabled()
  await openFullRules(page)
  const draft = page.getByRole('dialog', {name:'编辑基础 Markush规则',exact:true})
  await draft.getByText('比较候选通式',{exact:true}).click()
  await draft.getByRole('button', {name:'使用候选 C1-B',exact:true}).click()
  await expect(draft.getByRole('button', {name:'使用候选 C1-B',exact:true})).toBeDisabled()
  await draft.getByText('逐编号分配 · 3 条',{exact:true}).click()
  await expect(draft.getByRole('textbox', {name:'分子 1 的取代基'})).toBeVisible()
  await draft.getByRole('button', {name:'保存新版本并重算',exact:true}).click()
  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible()
  const coreDetails = page.locator('.structure-smiles').filter({hasText:'骨架 SMILES'})
  await coreDetails.getByText('骨架 SMILES',{exact:true}).click()
  await expect(coreDetails.getByText('c1cc([*:2])cc([*:1])n1',{exact:true})).toBeVisible()
  await coreDetails.getByText('骨架 SMILES',{exact:true}).click()
  await expect(page.getByText('精确覆盖', {exact:true}).first()).toBeVisible({timeout:18000})
  await page.setViewportSize({width:1920,height:1080})
  const formula = page.getByRole('img',{name:'通式骨架',exact:true})
  await expect(formula).toHaveAttribute('src', /monochrome=true/)
  await expect.poll(()=>formula.evaluate(img=>{
    const image=img.getBoundingClientRect()
    const frame=img.parentElement.getBoundingClientRect()
    return img.naturalWidth>0 && image.top>=frame.top && image.bottom<=frame.bottom
  })).toBe(true)
  const substitutes = page.getByRole('region',{name:'通式取代基'})
  await expect(substitutes.getByLabel('查看取代基组合',{exact:true})).toBeHidden()
  await substitutes.locator(':scope > details > summary').click()
  const choices = substitutes.getByLabel('查看取代基组合',{exact:true})
  await expect(choices).toHaveValue('assigned')
  await expect(substitutes.locator('.substituent strong')).toHaveText(['R1','R2'])
  await choices.selectOption('1')
  await expect(choices).toHaveValue('1')
  await expect(substitutes.locator('.substituent strong')).toHaveText(['R1','R2'])
  await page.getByRole('button', {name:'确认本版本',exact:true}).click()
  await page.getByRole('dialog').getByRole('button', {name:'确认版本',exact:true}).click()
  await expect(page.getByText('IP 已确认', {exact:true})).toBeVisible({timeout:12000})
  const download = page.waitForEvent('download')
  await page.getByRole('link', {name:'导出方案 Word',exact:true}).click()
  expect((await download).suggestedFilename()).toMatch(/markush-.*\.docx$/)
  await page.screenshot({path:testInfo.outputPath('workbench.png'),fullPage:true})
  await nav.getByRole('button',{name:'版本记录',exact:true}).click()
  await page.getByRole('button',{name:'审核意见',exact:true}).click()
  await page.getByRole('button', {name:'生成证据包',exact:true}).click()
  await expect(page.getByLabel('WorkBuddy 提示词')).toBeVisible()
  await expect(page.getByLabel('WorkBuddy 提示词')).toHaveValue(/C1-B/)
  await page.getByLabel('粘贴建议 JSON').fill(JSON.stringify({suggestions:[{
    severity:'info', text:'请优先复核候选 C1。', candidate_id:'C1', evidence_ids:[],
  }]}))
  await page.getByRole('button', {name:'导入审核意见',exact:true}).click()
  await expect(page.getByText('请优先复核候选 C1。')).toBeVisible()

  await page.getByRole('button',{name:'新建项目',exact:true}).last().click()
  await page.getByLabel('项目名称',{exact:true}).fill('合成案例 · 对齐核查')
  await page.getByRole('button',{name:'创建项目',exact:true}).click()
  await uploadCsv(page, fixturePath('06_alignment_ambiguity.csv'))
  await expect(page.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'查看分组通式方案',exact:true}).click()
  await openFullRules(page)
  await draft.getByText('按编号重提通式',{exact:true}).click()
  await draft.getByRole('checkbox',{name:'A-01',exact:true}).check()
  await draft.getByLabel('重提骨架 SMILES').fill('c1ccccc1')
  await draft.getByRole('button',{name:'预览所选分子',exact:true}).click()
  await draft.getByText('查看失败结构或对齐位置', {exact:true}).click()
  const molecule = draft.getByRole('img', {name:'分子 A-01 的对齐结构',exact:true})
  await expect(molecule).toHaveAttribute('src', /monochrome=true/)
  await draft.getByRole('button', {name:'查看对齐 1',exact:true}).click()
  await expect(molecule).toHaveAttribute('src', /highlight=/)
  const firstAlignment = await molecule.getAttribute('src')
  await draft.getByRole('button', {name:'查看对齐 2',exact:true}).click()
  await expect(molecule).not.toHaveAttribute('src', firstAlignment)
  await expect(draft.getByRole('button',{name:'采用本次重提',exact:true})).toBeDisabled()
  expect(errors).toEqual([])
})

test('上传 120 条合成结构并核算完整覆盖', async ({ page }) => {
  await openProject(page, '合成案例 · 六个系列')
  await uploadCsv(page, fixturePath('11_panel_120.csv'))
  const batch = page.locator('.stats-grid')
  await expect(page.locator('.draft-preview').getByRole('button',{name:/^式（I-/})).toHaveCount(6,{timeout:15000})
  await expect(batch).toContainText('输入分子')
  await expect(batch.locator('strong').first()).toHaveText('120')
  const grouped = page.getByRole('article',{name:'分组通式',exact:true})
  await expect(grouped).toContainText('6 套带变量通式')
  await expect(grouped).toContainText('精确覆盖 120 / 120')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('link',{name:'导出方案 Word',exact:true})).toBeVisible()
})

test('自动保留两个固定环并导出桥接组合', async ({ page }, testInfo) => {
  await openProject(page, '两个固定环与可变连接链')
  const csv = Buffer.from('id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO\n')
  await uploadCsv(page, {name:'two-rings.csv', mimeType:'text/csv', buffer:csv})
  await expect(page.getByText('回拼一致 4 / 4',{exact:true})).toBeVisible({timeout:15000})
  const grouped = page.getByRole('article',{name:'分组通式',exact:true})
  await expect(grouped).toContainText('另有 1 个固定结构')
  await page.getByRole('button',{name:'式（I-1）',exact:true}).click()
  const formula = page.getByRole('img',{name:'通式骨架',exact:true})
  await expect.poll(()=>formula.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  const substitutions = page.getByRole('region',{name:'通式取代基'})
  await expect(substitutions).toContainText('整组取代基组合 · 3 组')
  await substitutions.locator(':scope > details > summary').click()
  await expect(substitutions.locator('.substituent strong')).toHaveText(['R1、R2'])
  await expect(substitutions.getByText('波浪线端自左至右连接 R1、R2',{exact:true})).toBeVisible()
  const fragment = substitutions.getByRole('img',{name:'R1、R2 的取代基结构',exact:true})
  await expect.poll(()=>fragment.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  await expect(fragment).toHaveAttribute('src', /[&?]substituent=true/)
  await substitutions.getByLabel('查看取代基组合',{exact:true}).selectOption('2')
  await expect(substitutions.locator('.substituent strong')).toHaveText(['R1、R2'])
  await expect(substitutions.getByText('波浪线端自左至右连接 R1、R2',{exact:true})).toBeVisible()
  await expect.poll(()=>fragment.evaluate(img=>img.complete && img.naturalWidth>0)).toBe(true)
  await substitutions.screenshot({path:testInfo.outputPath('bridge-attachment-ends.png')})
  const download = page.waitForEvent('download')
  await page.getByRole('link',{name:'导出方案 Word',exact:true}).click()
  await (await download).saveAs(testInfo.outputPath('bridge-two-rings.docx'))
})

test('正文片段直接打开画布，编辑后用同一版本核算和导出', async ({ page }, testInfo) => {
  const pageErrors = []
  page.on('pageerror', error => pageErrors.push(error.message))
  await openProject(page, '合成案例 · 图文草稿编辑')
  await uploadCsv(page, {name:'editable-bridge.csv', mimeType:'text/csv', buffer:Buffer.from(
    'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\n')})
  const draft = page.getByRole('region',{name:'基础马库什权利要求草稿'})
  await expect(draft.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible({timeout:15000})
  await expect(draft.getByText('成文核对通过',{exact:true})).toBeVisible()
  await draft.getByText('结构核对记录',{exact:true}).click()
  await expect(draft.getByRole('table',{name:'取代基连接位置对照'})).toBeVisible()
  const sources = draft.locator('li').filter({has:page.getByRole('button',{name:'片段 A1',exact:true})})
  await expect(sources.getByText('A',{exact:true})).toBeVisible()
  const oldVersion = await draft.locator('.version-meta code').innerText()
  await expect(draft.getByRole('img',{name:'式（I-1）结构式'})).toBeVisible()
  const editableWord = draft.getByRole('link',{name:'导出方案 Word',exact:true})
  await expect(editableWord).toBeEnabled()
  await expect(draft.getByRole('link',{name:/导出.*Word/})).toHaveCount(1)
  const wordRoute = /\/word\?chemdraw=true&image_fallback=true$/
  await page.route(wordRoute, route=>route.fulfill({status:409,
    json:{detail:'Word 正文的结构式有误，无法导出。'}}))
  await editableWord.click()
  await expect(draft.getByRole('alert')).toContainText('结构式有误')
  await page.unroute(wordRoute)
  const imageWord = await page.request.get((await editableWord.getAttribute('href')).split('?')[0])
  expect(imageWord.ok()).toBe(true)
  await page.route(wordRoute, route=>route.fulfill({response:imageWord}))
  const fallbackDownload = page.waitForEvent('download')
  await editableWord.click()
  expect((await fallbackDownload).suggestedFilename()).toMatch(/^markush-[0-9a-f]+\.docx$/)
  await expect(draft.getByRole('alert')).toHaveCount(0)
  await page.unroute(wordRoute)
  const firstReference = draft.locator('.draft-line button[data-fragment="片段 A1"]')
  await expect(firstReference.getByRole('img')).toBeVisible()
  await expect(draft.locator('.draft-line').filter({hasText:/连接R1、R2的基团选自.*波浪线端自左至右依次连接R1、R2/})).toHaveCount(1)
  await expect(firstReference).not.toContainText('a1')
  await expect(draft.locator('.draft-line').filter({hasText:/片段 A\d+/})).toHaveCount(0)
  await firstReference.click()
  const editor = page.getByRole('dialog',{name:'编辑结构 · 片段 A1',exact:true})
  const save = editor.getByRole('button',{name:'保存并重新核算'})
  await expect(save).toBeEnabled({timeout:15000})
  await page.keyboard.press('Escape')
  await expect(editor).toBeHidden()
  await firstReference.click()
  await expect(save).toBeEnabled({timeout:15000})
  expect(pageErrors).toEqual([])
  const canvas = editor.getByTestId('canvas')
  await expect(canvas).toBeVisible()
  const reference = editor.getByRole('complementary',{name:'正文片段对照'})
  await expect(reference.getByRole('img',{name:'编辑前的片段结构图'})).toBeVisible()
  await expect(reference).toContainText('图中波浪线端自左至右依次连接 R1、R2。')
  const waves = canvas.locator('path[data-fragment-attachment]')
  await expect(waves).toHaveCount(2)
  for (const site of ['R1','R2']) {
    await expect(canvas.locator(`path[data-fragment-attachment="${site}"]`)).toBeVisible()
    await expect(canvas.getByText(site,{exact:true})).toBeHidden()
  }
  await expect.poll(()=>waves.first().evaluate(path=>{
    const point=path.getPointAtLength(path.getTotalLength()/2).matrixTransform(path.getScreenCTM())
    return [...path.ownerSVGElement.querySelectorAll('path[stroke="#000000"]:not([data-fragment-attachment])')].some(bond=>{
      const start=bond.getPointAtLength(0).matrixTransform(bond.getScreenCTM())
      const end=bond.getPointAtLength(bond.getTotalLength()).matrixTransform(bond.getScreenCTM())
      const dx=end.x-start.x, dy=end.y-start.y
      const along=((point.x-start.x)*dx+(point.y-start.y)*dy)/(dx*dx+dy*dy)
      return along>0&&along<1&&Math.abs((point.x-start.x)*dy-(point.y-start.y)*dx)/Math.hypot(dx,dy)<1
    })
  })).toBe(true)
  await save.click()
  await expect(editor.getByRole('alert')).toHaveText('修改前后是同一个结构。')
  await editor.getByText('通过 SMILES 载入结构',{exact:true}).click()
  const smiles = editor.getByLabel('结构 SMILES')
  const load = editor.getByRole('button',{name:'载入画布'})
  const original = await smiles.inputValue()
  await smiles.fill('CC(C)(O)[*:4]')
  await load.click()
  await expect(waves).toHaveCount(1)
  await expect(canvas.locator('path[data-fragment-attachment="R4"]')).toBeVisible()
  await save.click()
  await expect(editor.getByRole('alert')).toContainText('必须保留原有的连接端点编号')
  await expect(draft.locator('.version-meta code')).toHaveText(oldVersion)

  await smiles.fill(original)
  await load.click()
  await expect(load).toBeEnabled()
  await editor.getByText('通过 SMILES 载入结构',{exact:true}).click()
  // The two bond segments meet at the carbon between the R sites.
  const carbon = await canvas.evaluate(svg=>{
    const bonds = [...svg.querySelectorAll('path[stroke="#000000"]:not([data-fragment-attachment])')]
    if (bonds.length!==2) throw new Error('Expected two bonds in the loaded one-carbon fragment')
    const points = bonds.map(path=>[0,path.getTotalLength()].map(length=>path.getPointAtLength(length).matrixTransform(path.getScreenCTM())))
    const meeting = points[0].find(p=>points[1].some(q=>Math.hypot(p.x-q.x,p.y-q.y)<0.5))
    if (!meeting) throw new Error('The fragment bonds do not meet')
    return {x:meeting.x,y:meeting.y}
  })
  await editor.getByTestId('O-button').click()
  await page.mouse.click(carbon.x,carbon.y)
  await expect(waves).toHaveCount(2)
  await editor.screenshot({path:testInfo.outputPath('direct-editor.png')})
  await save.click()
  await expect(editor).toHaveCount(0)
  await expect(draft.locator('.version-meta code')).not.toHaveText(oldVersion)
  await expect(draft.getByText('回拼一致 2 / 3',{exact:true})).toBeVisible()
  await expect(draft.getByText('待核对稿',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'带差异确认',exact:true})).toBeEnabled()
  const editedFigure = draft.locator('.draft-line button[data-fragment="片段 A1"]').getByRole('img')
  await expect(editedFigure).toBeVisible()
  const editedSource = await editedFigure.getAttribute('src')
  expect(new URL(editedSource,page.url()).searchParams.get('smiles')).toBe('O([*:1])[*:2]')
  const wordDownload = page.waitForEvent('download')
  await draft.getByRole('link',{name:'导出方案 Word',exact:true}).click()
  await (await wordDownload).saveAs(testInfo.outputPath('edited-stage1.docx'))
  await draft.screenshot({path:testInfo.outputPath('document-preview.png')})
})

test('通式和固定结构可直接编辑并分别生成新版本', async ({ page }) => {
  await openProject(page, '合成案例 · 通式和固定结构图')
  await uploadCsv(page, {name:'core-and-fixed.csv', mimeType:'text/csv', buffer:Buffer.from(
    'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO\n')})
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(draft.getByText('回拼一致 4 / 4',{exact:true})).toBeVisible({timeout:15000})
  await page.getByRole('button',{name:'查看分组通式方案',exact:true}).click()
  const version = draft.locator('.version-meta code')

  async function replaceFromDrawing(label, transform, count) {
    const previous = await version.innerText()
    await draft.getByRole('button',{name:'编辑结构 '+label,exact:true}).click()
    const editor = page.getByRole('dialog',{name:'编辑结构 · '+label,exact:true})
    const save = editor.getByRole('button',{name:'保存并重新核算'})
    await expect(save).toBeEnabled({timeout:15000})
    const input = editor.getByLabel('结构 SMILES')
    await expect(input).toBeHidden()
    await editor.getByText('通过 SMILES 载入结构',{exact:true}).click()
    const replacement = transform(await input.inputValue())
    await input.fill(replacement)
    await editor.getByRole('button',{name:'载入画布'}).click()
    await save.click()
    await expect(editor).toHaveCount(0)
    await expect(version).not.toHaveText(previous)
    await expect(draft.getByText(`回拼一致 ${count} / 4`,{exact:true})).toBeVisible()
  }
  await replaceFromDrawing('式（I-1）', source=>source.replace('F','Cl'), 1)
  await replaceFromDrawing('化合物（F1）', ()=> 'CC(=O)NCCF', 0)
  await expect(draft.getByRole('img',{name:'化合物（F1）结构式',exact:true})).toHaveAttribute('src',/NCCF/)
})

test('载入相连的 R 位、逐编号设置取值并导出 Word', async ({page}, testInfo) => {
  const name = '合成案例 · 编辑新增 R 位'
  await openProject(page, name)
  const project = await page.getByRole('option',{name,exact:true}).getAttribute('data-project')
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'variables.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,CCCC\nB,CCOCC\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const groups = [{name:'series',core:'CC[*:3]',assignments:{A:['CC[*:3]'],B:['CCO[*:3]']},combinations:null}]
  const saved = await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups}})
  expect(saved.ok()).toBe(true)
  await page.reload()

  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(draft.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
  const edit = draft.getByRole('button',{name:'编辑结构 式（I-1）',exact:true})
  const editor = page.getByRole('dialog',{name:'编辑结构 · 式（I-1）',exact:true})
  const input = editor.getByLabel('结构 SMILES')
  const load = editor.getByRole('button',{name:'载入画布',exact:true})
  const canvas = editor.getByTestId('canvas')
  const save = editor.getByRole('button',{name:'保存并重新核算',exact:true})

  for (const smiles of ['CC([R3])[R6]', 'CC[*:3][*:6]']) {
    await edit.click()
    await editor.getByText('通过 SMILES 载入结构',{exact:true}).click()
    await input.fill(smiles)
    await load.click()
    await expect(canvas.getByText('R3',{exact:true})).toBeVisible()
    await expect(canvas.getByText('R6',{exact:true})).toBeVisible()
    await save.click()
    await expect(editor).toHaveCount(0)
    await expect(draft.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
    await expect(draft.getByText('成文核对通过',{exact:true})).toBeVisible()
  }
  await edit.click()
  await expect(canvas.getByText('R3',{exact:true})).toBeVisible()
  await expect(canvas.getByText('R6',{exact:true})).toBeVisible()
  await editor.getByRole('button',{name:'取消',exact:true}).click()
  await draft.getByRole('button',{name:'调整切分位置',exact:true}).click()
  const rules=page.getByRole('dialog',{name:'设置相连变量拆分',exact:true})
  await rules.getByRole('tab',{name:'单条微调',exact:true}).click()
  await expect(rules.getByRole('region',{name:'相连 R 位的连接端点'})).toContainText('[*:1] 接R6')
  await expect(rules.getByRole('button',{name:'高级规则编辑',exact:true})).toHaveCount(0)
  const record=rules.getByLabel('分子编号',{exact:true})
  const r3=rules.getByLabel('R3 取值',{exact:true})
  const r6=rules.getByLabel('R6 取值',{exact:true})
  await expect(record).toHaveValue('A')
  await r3.fill('[*:3]C[*:1]')
  await r6.fill('C[*:1]')
  await rules.getByRole('button',{name:'下一条',exact:true}).click()
  await expect(record).toHaveValue('B')
  await r3.fill('[*:3]O[*:1]')
  await r6.fill('CC[*:1]')
  await expect(rules.getByRole('status')).toHaveText('已填写 2 / 2')
  await record.selectOption('A')
  await expect(r3).toHaveValue('[*:3]C[*:1]')
  await rules.screenshot({path:testInfo.outputPath('linked-r-values.png')})
  await rules.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await expect(rules).toHaveCount(0)
  await expect(draft.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
  await expect(draft.getByText('成文核对通过',{exact:true})).toBeVisible()
  await expect(draft.locator('.draft-line.limit').filter({hasText:/R3选自.*骨架.*R6|R3选自.*R6.*骨架/})).toHaveCount(1)
  await expect(draft.locator('.draft-line.limit').filter({hasText:/R6选自.*连接R3/})).toHaveCount(1)
  const download=page.waitForEvent('download')
  await draft.getByRole('link',{name:'导出方案 Word',exact:true}).click()
  await (await download).saveAs(testInfo.outputPath('linked-r-draft.docx'))
})

test('选择一次拆法即可批量填写并重新核算', async ({page}, testInfo) => {
  const name='合成案例 · 批量拆分相连 R 位'
  await openProject(page, name)
  const project = await page.getByRole('option',{name,exact:true}).getAttribute('data-project')
  const root='/api/projects/'+project
  const headers={'X-Markush-Request':'1'}
  const upload=await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'split.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,CCC\nB,CCCC\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id}=await upload.json()
  const groups=[{name:'series',core:'CC[*:3][*:6]',assignments:{A:['C[*:3]'],B:['CC[*:3]']},combinations:null}]
  const saved=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups}})
  expect(saved.ok()).toBe(true)
  await page.reload()
  const draft=page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'查看分组',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'设置相连变量拆分',exact:true})
  await dialog.getByRole('tab',{name:'按相同片段拆分',exact:true}).click()
  await expect(dialog.getByLabel('选择拆法')).toContainText('匹配 2 条')
  await expect(dialog.getByText('1 条短片段以氢作为 R6 的取值。')).toBeVisible()
  await dialog.getByRole('button',{name:'按这个拆法批量填写',exact:true}).click()
  await expect(dialog.getByRole('status')).toContainText('已回拼通过并填入 2 条')
  await dialog.screenshot({path:testInfo.outputPath('batch-split.png')})
  await dialog.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await expect(draft.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
  await expect(draft.locator('.draft-line.limit').filter({hasText:/R6.*H.*连接R3/})).toHaveCount(1)
})

test('总通式显示元素变化与不存在的连接位并保存', async ({page}) => {
  await openProject(page, '合成案例 · 总通式元素变化')
  const project = await page.getByRole('option',{name:'合成案例 · 总通式元素变化',exact:true}).getAttribute('data-project')
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const data = 'id,SMILES\nA,CN1CCN(C(=O)c2c(Cl)c3ccccc3n2C)CC1\nB,CN1CCN(C(=S)c2c(Cl)n3ccccc3n2)CC1\n'
  const imported = await page.request.post(root+'/imports',{headers,multipart:{file:{name:'elements.csv',mimeType:'text/csv',buffer:Buffer.from(data)}}})
  const {batch_id} = await imported.json()
  const {records} = await (await page.request.get(root+'/batches/'+batch_id)).json()
  const groups = records.map(row=>({name:row.id,core:row.key,assignments:{[row.id]:[]},combinations:null}))
  const saved = await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'元素变化基础稿',groups}})
  expect(saved.ok()).toBe(true)
  await page.reload()
  await expect(page.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
  const primary = page.getByRole('article',{name:'唯一通式',exact:true})
  await primary.getByRole('button',{name:'试算唯一通式',exact:true}).click()
  await expect(primary.getByText('精确覆盖 2 / 2',{exact:true})).toBeVisible()
  await primary.getByText('对齐与技术详情',{exact:true}).click()
  await expect(primary.getByRole('status')).toContainText('参考位置对齐通过')
  const draft = page.getByRole('region',{name:'唯一通式 · 基础权利要求草稿',exact:true})
  const formula = draft.locator('.draft-formula img')
  await expect.poll(()=>formula.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  const head = (await (await page.request.get(root)).json()).project.head_id
  await formula.click()
  const editor = page.getByRole('dialog',{name:'编辑结构 · 式（I-1）',exact:true})
  await expect(editor.getByTestId('canvas')).toBeVisible()
  await expect(editor.getByRole('button',{name:'保存并重新核算',exact:true})).toBeEnabled()
  await expect(editor.getByTestId('canvas').getByText('X1',{exact:true})).toBeVisible()
  await expect(editor.getByTestId('canvas').getByText('X2',{exact:true})).toBeVisible()
  await expect(editor.getByRole('link',{name:'下载当前版本 CDXML',exact:true})).toHaveAttribute('href',/\/api\/structure\/cdxml\?/)
  await editor.getByText('对照编辑前的通式',{exact:true}).click()
  await expect(editor.getByRole('img',{name:'编辑前的通式结构图'})).toBeVisible()
  await editor.getByText('对照编辑前的通式',{exact:true}).click()
  await editor.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await expect(editor.getByRole('alert')).toHaveText('修改前后是同一个结构。')
  await editor.getByRole('button',{name:'取消',exact:true}).click()
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(head)
  await page.getByLabel('选择分子',{exact:true}).selectOption('B')
  const substituents = page.getByRole('region',{name:'通式取代基'})
  await expect(substituents.getByLabel('查看整组组合')).toBeHidden()
  await substituents.locator(':scope > details > summary').click()
  await expect(substituents.getByText('不存在',{exact:true})).toBeVisible()
  await expect(substituents.getByText(/X1 =/)).toBeVisible()
  const wordResponse = page.waitForResponse(/\/total-formula\/word\?chemdraw=true&image_fallback=true$/)
  const download = page.waitForEvent('download')
  await draft.getByRole('link',{name:'导出方案 Word',exact:true}).click()
  expect((await download).suggestedFilename()).toMatch(/total-formula\.docx$/)
  expect((await wordResponse).headers()['x-markush-word-format']).toBe('chemdraw')
  await formula.click()
  await editor.getByText('通过 SMILES 载入结构',{exact:true}).click()
  const smiles = editor.getByLabel('结构 SMILES')
  const original = await smiles.inputValue()
  expect(original).toContain('Cl')
  await smiles.fill(original.replace('Cl','F'))
  await editor.getByRole('button',{name:'载入画布',exact:true}).click()
  await expect(editor.getByRole('button',{name:'保存并重新核算',exact:true})).toBeEnabled()
  const canvas = editor.getByTestId('canvas')
  const sulfur = canvas.getByTestId('atom').filter({hasText:/^S$/})
  await expect(sulfur).toBeVisible()
  await editor.getByRole('button',{name:'O',exact:true}).click()
  await sulfur.click({force:true})
  await expect(canvas.getByTestId('atom').filter({hasText:/^O$/})).toBeVisible()
  await expect(canvas.getByText('X1',{exact:true})).toBeVisible()
  await editor.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await expect(editor).toHaveCount(0)
  await expect(page.getByText('唯一通式草稿',{exact:true})).toBeVisible()
  await expect(page.getByText('回拼一致 0 / 2',{exact:true})).toBeVisible()
})

test('唯一通式与分组通式切换预览，导出和采用跟随当前方案', async ({ page }, testInfo) => {
  await openProject(page, '合成案例 · 两套通式方案')
  const list = page.getByRole('option',{name:'合成案例 · 两套通式方案',exact:true})
  const project = await list.getAttribute('data-project')
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const data = 'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\n'
  const imported = await page.request.post(root+'/imports',{headers,multipart:{file:{name:'linked-rings.csv',
    mimeType:'text/csv',buffer:Buffer.from(data)}}})
  expect(imported.ok()).toBe(true)
  const {batch_id} = await imported.json()
  const core = 'Fc1ccc([*:1])cc1.c1ccc([*:2])nc1'
  const first = {name:'一类桥接结构',core,assignments:{A:['C([*:1])[*:2]'],B:['C(C[*:2])[*:1]']}}
  const second = {name:'二类桥接结构',core,assignments:{C:['C(OC[*:2])[*:1]']}}
  const saved = await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'原多通式草稿',groups:[first,second]}})
  expect(saved.ok()).toBe(true)
  const {revision_id:original} = await saved.json()
  await page.reload()

  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible({timeout:15000})
  const comparison = page.getByRole('region',{name:'基础通式方案'})
  const primary = comparison.getByRole('article',{name:'唯一通式'})
  const grouped = comparison.getByRole('article',{name:'分组通式'})
  await expect(comparison.locator('.scheme-title')).toHaveText(['唯一通式','分组通式'])
  await expect(primary.getByText('优先试算',{exact:true})).toBeVisible()
  await expect(grouped.getByText('当前基础稿',{exact:true})).toBeVisible()
  await expect(grouped).toContainText('2 套带变量通式')
  await expect(grouped).toContainText('精确覆盖 3 / 3')
  await expect(page.locator('.stats-grid .stat strong').first()).toHaveText('3')
  let limitedResultShown = false
  await page.route('**/total-formula', async route => {
    if (route.request().method()==='GET'&&!limitedResultShown) {
      limitedResultShown = true
      await route.fulfill({status:200,json:{status:'search_limited',message:'合成验证：本次搜索达到时间上限。'}})
    } else await route.continue()
  })
  await primary.getByRole('button',{name:'试算唯一通式',exact:true}).click()
  await primary.getByRole('button',{name:'重新试算唯一通式',exact:true}).click()
  await expect(primary.getByText('精确覆盖 3 / 3',{exact:true})).toBeVisible({timeout:25000})
  await primary.getByText('对齐与技术详情',{exact:true}).click()
  await expect(primary.getByRole('status')).toContainText('参考位置对齐')
  await expect(comparison.getByText('漏 0 · 多 0',{exact:true})).toBeVisible()
  const draft = page.getByRole('region',{name:'唯一通式 · 基础权利要求草稿'})
  const totalSwitch = primary.getByRole('button',{name:'查看唯一通式方案'})
  const groupedSwitch = grouped.getByRole('button',{name:'查看分组通式方案'})
  await expect(totalSwitch).toHaveAttribute('aria-pressed','true')
  await expect(draft.getByText('唯一通式',{exact:true})).toBeVisible()
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  await expect(draft.getByText('1. 一种式（I-1）所示的化合物。',{exact:true})).toBeVisible()
  await expect(draft.getByRole('link',{name:'导出方案 Word',exact:true})).toHaveAttribute('href',/\/total-formula\/word\?chemdraw=true&image_fallback=true$/)
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'将唯一通式设为基础稿',exact:true})).toBeEnabled()
  await groupedSwitch.click()
  await expect(groupedSwitch).toHaveAttribute('aria-pressed','true')
  const groupedDraft = page.getByRole('region',{name:'分组通式 · 基础权利要求草稿'})
  await expect(groupedDraft.locator('.draft-formula')).toHaveCount(2)
  await expect(groupedDraft.getByRole('link',{name:'导出方案 Word',exact:true})).toHaveAttribute('href',
    root+'/revisions/'+original+'/word?chemdraw=true&image_fallback=true')
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeEnabled()
  await totalSwitch.click()
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  const picture = draft.locator('.draft-formula img')
  await expect.poll(()=>picture.evaluate(image=>image.naturalWidth)).toBeGreaterThan(0)
  await comparison.screenshot({path:testInfo.outputPath('total-formula-comparison.png')})
  await page.screenshot({path:testInfo.outputPath('stage1-scheme-workspace.png'),fullPage:true})
  await page.getByLabel('选择分子',{exact:true}).selectOption('C')
  const selectedSubstituents = page.getByRole('region',{name:'通式取代基'})
  await selectedSubstituents.locator(':scope > details > summary').click()
  await expect(selectedSubstituents.getByLabel('查看取代基组合')).toHaveValue('assigned')

  const download = page.waitForEvent('download')
  await draft.getByRole('link',{name:'导出方案 Word',exact:true}).click()
  expect((await download).suggestedFilename()).toMatch(/total-formula\.docx$/)
  const state = await (await page.request.get(root)).json()
  expect(state.project.head_id).toBe(original)

  await page.getByRole('button',{name:'将唯一通式设为基础稿'}).click()
  await expect(primary.getByText('当前基础稿',{exact:true})).toBeVisible()
  await expect(draft.getByText('唯一通式',{exact:true})).toBeVisible()
  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible()
  const after = await (await page.request.get(root)).json()
  expect(after.project.head_id).not.toBe(original)
  expect(after.versions.find(row=>row.id===after.project.head_id).parent_id).toBe(original)
  expect(after.versions.some(row=>row.id===original)).toBe(true)
  expect(after.jobs.some(job=>job.kind==='total_formula'&&job.target===after.project.head_id)).toBe(false)
  await page.reload()
  await expect(totalSwitch).toHaveAttribute('aria-pressed','true')
  await expect(primary).toContainText('当前基础稿')
  await expect(grouped).toContainText('原分组方案')
  await expect(primary).toContainText('精确覆盖 3 / 3')
  await expect(grouped).toContainText('精确覆盖 3 / 3')
  await expect(draft.getByRole('link',{name:'导出方案 Word',exact:true})).toHaveAttribute('href',
    root+'/revisions/'+after.project.head_id+'/word?chemdraw=true&image_fallback=true')
  await expect(comparison).not.toContainText('尚未试算整批总通式')
  await groupedSwitch.click()
  await expect(groupedSwitch).toHaveAttribute('aria-pressed','true')
  await expect(groupedDraft.locator('.draft-formula')).toHaveCount(2)
  await expect(groupedDraft.getByRole('link',{name:'导出方案 Word',exact:true})).toHaveAttribute('href',
    root+'/revisions/'+original+'/word?chemdraw=true&image_fallback=true')
  await expect(page.getByText('更多操作',{exact:true})).toHaveCount(0)
  await totalSwitch.click()
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(after.project.head_id)
})

test('两个入口得到相同的单一通式时只显示一份草稿', async ({page}) => {
  const name = '合成案例 · 同一通式'
  await openProject(page, name)
  const project = await page.getByRole('option',{name,exact:true}).getAttribute('data-project')
  const response = page.waitForResponse(r=>r.request().method()==='GET'&&r.url().endsWith('/total-formula')&&r.ok())
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  const result = await (await response).json()
  expect(result.equivalent).toBe(true)
  const draft = page.getByRole('region',{name:'基础马库什权利要求草稿'})
  await expect(draft.getByText('唯一通式',{exact:true})).toBeVisible()
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  const comparison = page.getByRole('region',{name:'基础通式方案'})
  await expect(comparison).toBeVisible()
  await expect(comparison).toContainText('当前基础稿已经是整批单一通式')
  await expect(draft.getByRole('link',{name:'导出方案 Word',exact:true})).toHaveAttribute('href',
    new RegExp('/projects/'+project+'/revisions/[^/]+/word\\?chemdraw=true&image_fallback=true$'))
})

test('两个不同的单一通式可以切换查看', async ({page}) => {
  const name = '合成案例 · 两种单一通式'
  await openProject(page, name)
  const project = await page.getByRole('option',{name,exact:true}).getAttribute('data-project')
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const data = 'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\n'
  const imported = await page.request.post(root+'/imports',{headers,multipart:{
    file:{name:'linked-rings.csv',mimeType:'text/csv',buffer:Buffer.from(data)}
  }})
  expect(imported.ok()).toBe(true)
  const {batch_id} = await imported.json()
  const group = {name:'同一芳环系列',core:'Fc1ccc([*:1])cc1',assignments:{
    A:['[*:1]Cc1ccccn1'],B:['[*:1]CCc1ccccn1'],C:['[*:1]COCc1ccccn1'],
  }}
  const saved = await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'单式分组稿',groups:[group]}})
  expect(saved.ok()).toBe(true)
  const {revision_id:revision} = await saved.json()
  await page.reload()
  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible()
  const total = await page.request.post(root+'/revisions/'+revision+'/total-formula',{headers})
  expect(total.ok()).toBe(true)
  await page.reload()

  const comparison = page.getByRole('region',{name:'基础通式方案'})
  const first = comparison.getByRole('button',{name:'查看唯一通式方案'})
  const second = comparison.getByRole('button',{name:'查看分组通式方案'})
  await expect(first).toHaveAttribute('aria-pressed','true')
  await expect(first).toContainText('1 套带变量通式')
  await expect(second).toContainText('1 套带变量通式')
  await second.click()
  await expect(second).toHaveAttribute('aria-pressed','true')
  await expect(page.getByRole('region',{name:'分组通式 · 基础权利要求草稿'}).locator('.draft-formula')).toHaveCount(1)
})

test('按编号重提桥连通式并保留未选结构', async ({ page }) => {
  await openProject(page, '合成案例 · 桥连系列')
  const bridge = await readFile(fixturePath('05_bridge_two_sites.csv'), 'utf8')
  await uploadCsv(page, {name:'bridge-and-control.csv', mimeType:'text/csv',
    buffer:Buffer.from(bridge.trimEnd()+'\nKEEP-01,CC(=O)O\n')})
  await expect(page.getByText('另有 4 个固定结构',{exact:true})).toBeVisible()
  const version = page.locator('.version-meta')
  await expect(version).toContainText('精确覆盖')
  const initial = await version.locator('code').textContent()

  await openFullRules(page)
  const editor = page.getByRole('dialog', {name:'编辑基础 Markush规则',exact:true})
  await editor.getByText('按编号重提通式',{exact:true}).click()
  await editor.getByLabel('筛选分子编号').fill('B-')
  await expect(editor.getByRole('checkbox', {name:'KEEP-01',exact:true})).toHaveCount(0)
  for (const id of ['B-01','B-02','B-03']) await editor.getByRole('checkbox', {name:id,exact:true}).check()
  const core = editor.getByLabel('重提骨架 SMILES')
  await core.fill('[*:1]c1ccccc1')
  await editor.getByRole('button', {name:'预览所选分子',exact:true}).click()
  await expect(editor.getByText('回拼通过 0 / 3',{exact:true})).toBeVisible()
  await expect(editor.getByRole('button', {name:'采用本次重提',exact:true})).toBeDisabled()
  await core.fill('[*:1]c1ccccc1[*:2]')
  await editor.getByRole('button',{name:'绘制重提骨架',exact:true}).click()
  const sketch = page.getByRole('dialog',{name:'绘制重提骨架',exact:true})
  await expect(sketch.getByRole('button',{name:'使用此结构'})).toBeEnabled({timeout:30000})
  await sketch.getByRole('button',{name:'使用此结构'}).click()
  await expect(sketch).toBeHidden()
  await editor.getByRole('button', {name:'预览所选分子',exact:true}).click()
  await expect(editor.getByText('回拼通过 3 / 3',{exact:true})).toBeVisible()
  const preview = editor.getByRole('region', {name:'重提通式预览'})
  await preview.getByText('系列 1 · 3 条',{exact:true}).click()
  await expect(preview.getByText('B-01',{exact:true})).toBeVisible()
  await expect(preview.getByText('KEEP-01',{exact:true})).toHaveCount(0)
  await editor.getByRole('button', {name:'采用本次重提',exact:true}).click()
  await expect(editor.getByText('已纳入当前草稿。保存新版本后重算整批覆盖。')).toBeVisible()
  await expect(editor.getByRole('heading', {name:'带 R 位的通式 · 1 套'})).toBeVisible()
  await expect(editor.getByText('固定结构 · 1 个',{exact:true})).toBeVisible()
  await expect(editor.getByRole('button', {name:'重提通式 1 · 3 条分配'})).toHaveAttribute('aria-pressed','true')
  await editor.getByRole('button', {name:'保存新版本并重算',exact:true}).click()

  const stats = page.locator('.stat')
  await expect(version.locator('code')).not.toHaveText(initial)
  await expect(version).toContainText('精确覆盖')
  await expect(stats.filter({hasText:'带 R 位的通式'}).locator('strong')).toHaveText('1')
  await expect(page.getByText('另有 1 个固定结构',{exact:true})).toBeVisible()
  await expect(page.getByText('保留 4',{exact:true})).toBeVisible()
  const scope = page.locator('.draft-preview')
  await expect(scope.getByRole('heading',{name:'分组通式 · 基础权利要求草稿'})).toBeVisible()
  await expect(scope.getByText(/适用通式|系列/)).toHaveCount(0)
  await scope.getByRole('button',{name:'式（I-1）',exact:true}).click()
  await expect(page.getByText('整组取代基组合 · 3 组',{exact:true})).toBeVisible()
  await page.getByRole('region',{name:'通式取代基'}).locator(':scope > details > summary').click()
  await expect(page.getByRole('img',{name:'R1、R2 的取代基结构',exact:true})).toBeVisible()
  await scope.getByLabel('查看固定结构',{exact:true}).selectOption({label:'化合物（F1）'})
  await expect(page.getByLabel('选择分子',{exact:true})).toHaveValue('KEEP-01')
  await expect(page.getByRole('img',{name:'固定结构',exact:true})).toHaveAttribute('src', /CC%28%3DO%29O|CC\(%3DO\)O/)
})

test('基础稿从部分核算重算后可以确认', async ({ page }) => {
  await openProject(page, '合成案例 · 核算口径')
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  const confirm = page.getByRole('button',{name:'确认本版本',exact:true})
  await expect(confirm).toBeEnabled()

  const editor = page.getByRole('dialog',{name:'编辑基础 Markush规则',exact:true})
  await openFullRules(page)
  await editor.getByLabel('核算口径').selectOption('open')
  await editor.getByRole('button',{name:'保存新版本并重算'}).click()

  const recheck = page.getByRole('button',{name:'按已列组合重算',exact:true})
  await expect(recheck).toBeEnabled()
  await expect(confirm).toHaveCount(0)
  await recheck.click()
  await expect(editor.getByLabel('核算口径')).toHaveValue('finite')
  await editor.getByRole('button',{name:'保存新版本并重算'}).click()
  await expect(confirm).toBeEnabled()

  await confirm.click()
  await expect(page.getByRole('dialog',{name:'记录人工复核'})).toBeVisible()
})

test('导入默认保留未指定立体信息并直接核算、确认和导出', async ({ page }) => {
  await page.route(/\/api\/projects\/[^/]+$/, async route => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    await route.fulfill({response,json:{...await response.json(),layering_enabled:false}})
  })
  await openProject(page, '合成案例 · 立体信息核算')
  const nav = page.getByRole('navigation',{name:'项目工作台'})
  await expect(nav.getByRole('button',{name:/分层撰写.*开发中/})).toBeDisabled()
  await expect(page.locator('.stage-track')).toContainText('功能开发中')
  await uploadCsv(page, {name:'stereo-as-provided.csv', mimeType:'text/csv',
    buffer:Buffer.from('id,SMILES\nV-01,COc1ccncc1\nV-02,CC(F)O\n')})
  await expect(page.getByText('另有 2 个固定结构',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'按 CSV 原样核算',exact:true})).toHaveCount(0)
  await expect(page.getByRole('dialog',{name:'确认按 CSV 原样核算'})).toHaveCount(0)
  await expect(page.getByText('提醒：1 条输入未指定立体信息，已保留原始状态。',{exact:true})).toBeVisible()
  await page.getByLabel('选择分子',{exact:true}).selectOption('V-02')
  await expect(page.getByText('立体信息未指定',{exact:true})).toBeVisible()
  await expect(page.getByText('精确覆盖',{exact:true})).toBeVisible()
  await expect(page.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  const review = page.getByRole('dialog',{name:'记录人工复核'})
  await expect(review.getByText('本版有 1 条按输入原样保留为立体信息未指定，请核对后确认。')).toBeVisible()
  await review.getByRole('button',{name:'确认版本',exact:true}).click()
  await expect(page.getByText('IP 已确认',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'进入分层撰写',exact:true})).toBeDisabled()
  await expect(page.getByText('分层撰写功能开发中。',{exact:true})).toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('link',{name:'导出方案 Word',exact:true}).click()
  expect((await download).suggestedFilename()).toMatch(/\.docx$/)
  await nav.getByRole('button',{name:'版本记录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'草稿版本',exact:true})).toBeVisible()
  await expect(page.getByRole('heading',{name:'后台任务',exact:true})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'项目操作记录',exact:true})).toHaveCount(0)
  const entry=page.locator('.list-link').filter({hasText:'已确认'})
  await expect(entry).toHaveCount(1)
  await entry.click()
  await expect(page.getByText('回拼一致 2 / 2',{exact:true})).toBeVisible()
})

test('生成进度区分排队、实际阶段、预计时间及超时后继续处理', async ({ page }, testInfo) => {
  await openProject(page, '合成案例 · 生成进度')
  let phase = 'queued'
  await page.route('**/api/projects/*', async route => {
    if (route.request().method() !== 'GET' || !/\/api\/projects\/[^/]+$/.test(new URL(route.request().url()).pathname)) {
      await route.continue(); return
    }
    const response = await route.fetch()
    const data = await response.json()
    if (!phase || !data.batch) { await route.fulfill({response}); return }
    // Hold UI snapshots while the real synthetic job completes independently.
    const job = data.jobs.find(item => item.kind === 'scaffolds')
    data.project.head_id = null
    data.versions = []
    data.jobs = [{...job, status:phase === 'queued' ? 'queued' : 'running', progress:'核对桥接片段',
      timing:phase === 'queued' ? null : {started_at:Date.now()/1000-(phase==='overdue'?25:3),
        completed:6,total:12,estimate_seconds:[5,15],estimate_samples:2}}]
    await route.fulfill({response,json:data})
  })
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  const card = page.getByRole('region',{name:'草稿处理进度'})
  const bar = card.getByRole('progressbar',{name:'通式生成进度'})
  await expect(card.getByText('等待前面的任务完成后开始处理')).toBeVisible()
  await expect(bar).not.toHaveAttribute('value')
  phase = 'running'
  await expect(card.getByText('核对桥接片段',{exact:true})).toBeVisible()
  await expect(bar).toHaveAttribute('value','6')
  await expect(card.getByText('已完成 6 / 12 个阶段，各阶段耗时不同')).toBeVisible()
  await expect(card.getByText(/预计总耗时：约 5 秒–15 秒/)).toBeVisible()
  await page.screenshot({path:testInfo.outputPath('generation-progress.png'),fullPage:true})
  phase = 'overdue'
  await expect(card.getByText('已超过参考耗时，仍在处理上述阶段，完成后会自动显示结果。')).toBeVisible()
  phase = null
  await expect(page.getByText('回拼一致 3 / 3',{exact:true})).toBeVisible()
  await expect(card).toHaveCount(0)
})

test('结构编辑弹窗支持拖动、缩放、最大化，且支持从历史版本一键恢复', async ({ page }) => {
  await openProject(page, '合成案例 · 恢复与弹窗调整')
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  const version = page.locator('.version-meta')
  await expect(version).toContainText('精确覆盖')
  const initialId = (await version.locator('code').textContent()).trim()

  // Open structure editor and verify drag-move, border-resize, and maximize/restore.
  await page.getByRole('button', {name:/^编辑结构 /}).first().click()
  const sketch = page.getByRole('dialog', {name:/编辑结构/})
  await expect(sketch.getByRole('button', {name:'保存并重新核算'})).toBeEnabled({timeout:30000})

  const beforeMove = await sketch.boundingBox()
  const header = sketch.locator('header h2')
  const headerBox = await header.boundingBox()
  await page.mouse.move(headerBox.x + 20, headerBox.y + 8)
  await page.mouse.down()
  await page.mouse.move(headerBox.x + 70, headerBox.y + 48, {steps:4})
  await page.mouse.up()
  const afterMove = await sketch.boundingBox()
  expect(afterMove.x).toBeGreaterThan(beforeMove.x + 20)
  expect(afterMove.y).toBeGreaterThan(beforeMove.y + 15)

  const se = sketch.locator('.modal-resize-se')
  const seBox = await se.boundingBox()
  await page.mouse.move(seBox.x + 6, seBox.y + 6)
  await page.mouse.down()
  await page.mouse.move(seBox.x + 66, seBox.y + 46, {steps:4})
  await page.mouse.up()
  const afterResize = await sketch.boundingBox()
  expect(afterResize.width).toBeGreaterThan(afterMove.width + 20)
  expect(afterResize.height).toBeGreaterThan(afterMove.height + 15)

  await sketch.getByRole('button', {name:'最大化窗口'}).click()
  const maximized = await sketch.boundingBox()
  expect(maximized.width).toBeGreaterThan(afterResize.width)
  await sketch.getByRole('button', {name:'还原窗口'}).click()
  await sketch.getByRole('button', {name:'取消'}).click()
  await expect(sketch).toBeHidden()

  // Create a second version by switching scope to open, then restore the first version.
  await openFullRules(page)
  const editor = page.getByRole('dialog', {name:'编辑基础 Markush规则', exact:true})
  await editor.getByLabel('核算口径').selectOption('open')
  await editor.getByRole('button', {name:'保存新版本并重算'}).click()
  await expect(version.locator('code')).not.toHaveText(initialId)
  await expect(page.getByRole('button', {name:'按已列组合重算', exact:true})).toBeVisible()

  await page.getByRole('navigation', {name:'项目工作台'}).getByRole('button', {name:'版本记录', exact:true}).click()
  const firstEntry = page.locator('.list-link').filter({hasText: initialId})
  await expect(firstEntry).toHaveCount(1)
  await firstEntry.click()
  await expect(page.getByText(`正在查看历史版本 ${initialId}`)).toBeVisible()
  await page.getByRole('button', {name:'恢复为此版本', exact:true}).click()
  const confirmDialog = page.getByRole('dialog', {name:'恢复历史版本', exact:true})
  await confirmDialog.getByRole('button', {name:'确认恢复', exact:true}).click()

  await expect(page.getByText(`已将历史版本 ${initialId} 恢复为当前版本。`)).toBeVisible()
  await expect(version).toContainText('精确覆盖')
  await expect(page.getByRole('button', {name:'确认本版本', exact:true})).toBeEnabled()
})

test('正文片段可拆分为多个子 R 位，预览匹配并生成专利层级草稿与 Word', async ({ page }, testInfo) => {
  const name = '合成案例 · 片段拆分子 R 位'
  await openProject(page, name)
  const project = await page.getByRole('option', {name, exact:true}).getAttribute('data-project')
  const root = '/api/projects/' + project
  const headers = {'X-Markush-Request': '1'}
  const csv = [
    'id,SMILES',
    'M1,COc1ccc(-c2ccccc2)cc1F',
    'M2,CCOc1ccc(-c2ccccc2)cc1Cl',
    'M3,COc1ccc(-c2ccccc2)cc1',
    'M4,Clc1cccc(-c2ccccc2)c1',
    'M5,c1ccc(-c2ccccc2)cc1',
    'M6,Brc1ccccc1',
  ].join('\n') + '\n'
  const upload = await page.request.post(root + '/imports', {headers, multipart: {file: {
    name: 'subsplit.csv', mimeType: 'text/csv', buffer: Buffer.from(csv),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const groups = [{
    name: 'series',
    core: 'c1ccccc1[*:2]',
    assignments: {
      M1: ['COc1ccc([*:2])cc1F'],
      M2: ['CCOc1ccc([*:2])cc1Cl'],
      M3: ['COc1ccc([*:2])cc1'],
      M4: ['c1ccc([*:2])cc1Cl'],
      M5: ['c1ccc([*:2])cc1'],
      M6: ['Br[*:2]'],
    },
    combinations: null,
  }]
  const saved = await page.request.post(root + '/revisions', {headers, data: {batch_id, stage: 1, title: name, groups}})
  expect(saved.ok()).toBe(true)
  await page.reload()

  const draft = page.getByRole('region', {name: /基础.*权利要求草稿/})
  await expect(draft.getByText('回拼一致 6 / 6', {exact:true})).toBeVisible({timeout:15000})

  // Open the first aromatic fragment and switch to split mode
  await draft.locator('.draft-line button[data-fragment="片段 A1"]').click()
  const editor = page.getByRole('dialog', {name: '编辑结构 · 片段 A1', exact:true})
  await expect(editor.getByRole('button', {name: '保存并重新核算'})).toBeEnabled({timeout:30000})
  await editor.getByRole('tab', {name: '拆分为子 R 位', exact:true}).click()
  await expect(editor.getByRole('button', {name: '预览拆分效果', exact:true})).toBeEnabled()

  // Load a 2-sub-R template via the SMILES helper (R2 = wavy mother attachment, R1 & R3 = new sub-R sites)
  await editor.getByText('通过 SMILES 载入结构', {exact:true}).click()
  await editor.getByLabel('结构 SMILES').fill('[*:2]c1ccc([*:1])c([*:3])c1')
  await editor.getByRole('button', {name: '载入画布', exact:true}).click()

  // Verify the original R2 stays wavy while new R1/R3 remain visible text labels
  const canvas = editor.getByTestId('canvas')
  await expect(canvas.locator('path[data-fragment-attachment="R2"]')).toBeVisible()
  await expect(canvas.getByText('R1', {exact:true})).toBeVisible()
  await expect(canvas.getByText('R3', {exact:true})).toBeVisible()

  await editor.getByRole('button', {name: '预览拆分效果', exact:true}).click()
  const preview = editor.getByRole('region', {name: '子 R 位拆分预览'})
  await expect(preview).toContainText('已匹配同组 5 / 6 种 R2 片段（覆盖 5 个分子）')
  await expect(preview).toContainText('R2a 取值')
  await expect(preview).toContainText('R2b 取值')
  await editor.screenshot({path: testInfo.outputPath('fragment-split-preview.png')})

  await editor.getByRole('button', {name: '保存拆分方案', exact:true}).click()
  await expect(editor).toHaveCount(0)
  await expect(draft.getByText('回拼一致 6 / 6', {exact:true})).toBeVisible({timeout:15000})
  await expect(draft.getByText('成文核对通过', {exact:true})).toBeVisible()
  await expect(draft.locator('.draft-line').filter({hasText: /在一些实施方案中，R2a选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line').filter({hasText: /在一些实施方案中，R2b选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line').filter({hasText: /上述含R2a和R2b的R2基团具体选自/})).toHaveCount(1)
  await expect(draft.getByLabel('已拆分的子 R 位')).toContainText('R2 → R2a、R2b（覆盖 5 种片段）')
  await draft.screenshot({path: testInfo.outputPath('fragment-split-draft.png')})

  const download = page.waitForEvent('download')
  await draft.getByRole('link', {name: '导出方案 Word', exact:true}).click()
  await (await download).saveAs(testInfo.outputPath('fragment-split.docx'))

  // Undo split cleanly from the draft strip
  await draft.getByRole('button', {name: '撤销 R2 的 R2a、R2b 拆分', exact:true}).click()
  await expect(page.getByText('已撤销该子 R 位拆分并生成新版本。')).toBeVisible({timeout:15000})
  await expect(draft.getByLabel('已拆分的子 R 位')).toHaveCount(0)
  await expect(draft.getByText('回拼一致 6 / 6', {exact:true})).toBeVisible()
})

test('侧边栏清晰展示多个项目并支持搜索切换，且重提通式兼容多种 Markush SMILES', async ({ page }) => {
  await openProject(page, '历史项目 A')
  await uploadCsv(page, {name: 'smiles-compat.csv', mimeType: 'text/csv',
    buffer: Buffer.from('id,SMILES\nM1,Fc1nccc(C)c1\nM2,Clc1nccc(CC)c1\n')})
  await expect(page.getByText('回拼一致 2 / 2', {exact:true})).toBeVisible({timeout:15000})
  const list = page.getByRole('listbox', {name: '选择项目'})
  const initialCount = await list.getByRole('option').count()
  for (const title of ['历史项目 B', '历史项目 C', '历史项目 D']) {
    await page.getByRole('button', {name: '新建项目', exact:true}).first().click()
    const createDialog = page.getByRole('dialog', {name: '新建项目'})
    await createDialog.getByLabel('项目名称').fill(title)
    await createDialog.getByRole('button', {name: '创建项目', exact:true}).click()
    await expect(page.getByRole('heading', {name: title, exact:true})).toBeVisible()
  }

  // Count badge & search box appear for 4+ projects; older project is easy to find & switch back to
  await page.reload()
  await expect(page.getByLabel(`共 ${initialCount + 3} 个项目`)).toBeVisible()
  const search = page.getByLabel('搜索项目', {exact:true})
  await expect(search).toBeVisible()
  await search.fill('项目 A')
  await expect(list.getByRole('option')).toHaveCount(1)
  await list.getByRole('option', {name: '历史项目 A', exact:true}).click()
  await expect(page.getByRole('heading', {name: '历史项目 A', exact:true})).toBeVisible()
  await search.fill('')
  await expect(list.getByRole('option')).toHaveCount(initialCount + 3)

  await expect(page.getByText('回拼一致 2 / 2', {exact:true})).toBeVisible({timeout:15000})
  await expect(page.getByRole('button', {name:'编辑完整规则', exact:true})).toBeHidden()
  await openFullRules(page)
  const editor = page.getByRole('dialog', {name: '编辑基础 Markush规则', exact:true})
  await editor.getByText('按编号重提通式', {exact:true}).click()
  await editor.getByRole('checkbox', {name: 'M1', exact:true}).check()
  await editor.getByRole('checkbox', {name: 'M2', exact:true}).check()
  await editor.getByLabel('重提骨架 SMILES').fill('R1c1nccc(c1)R2')
  await editor.getByRole('button', {name: '预览所选分子', exact:true}).click()
  await expect(editor.getByText('回拼通过 2 / 2', {exact:true})).toBeVisible({timeout:15000})
  await editor.getByRole('button', {name: '绘制重提骨架', exact:true}).click()
  const canvasEditor = page.getByRole('dialog', {name: '绘制重提骨架', exact:true})
  const useStructure = canvasEditor.getByRole('button', {name: '使用此结构', exact:true})
  await expect(useStructure).toBeEnabled({timeout:15000})
  await canvasEditor.getByTestId('canvas').getByText('R2', {exact:true}).click()
  await canvasEditor.getByRole('textbox', {name: '自定义变量名'}).fill('Y1')
  await canvasEditor.getByRole('button', {name: '应用到选中原子', exact:true}).click()
  await useStructure.click()
  await expect(editor.getByLabel('重提骨架 SMILES')).toHaveValue(/Y1/)
  await editor.getByRole('button', {name: '预览所选分子', exact:true}).click()
  await expect(editor.getByText('回拼通过 2 / 2', {exact:true})).toBeVisible({timeout:15000})
})

test('指定骨架画布回填和重开时保留自定义变量名', async ({page}) => {
  await openProject(page, '指定骨架自定义变量')
  const id = await page.getByRole('option', {name: '指定骨架自定义变量', exact:true}).getAttribute('data-project')
  const imported = await page.request.post(`/api/projects/${id}/imports`, {
    headers:{'X-Markush-Request':'1'},
    multipart:{file:{name:'core-input.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nM1,CCF\nM2,CCCl\n')}},
  })
  expect(imported.ok()).toBe(true)
  await page.reload()
  const input = page.getByLabel('指定骨架 SMILES', {exact:true})
  await input.fill('CCR1')
  const draw = page.getByRole('button', {name:'绘制指定骨架', exact:true})
  await draw.click()
  const editor = page.getByRole('dialog', {name:'绘制指定骨架', exact:true})
  const useStructure = editor.getByRole('button', {name:'使用此结构', exact:true})
  await expect(useStructure).toBeEnabled({timeout:15000})
  await editor.getByTestId('canvas').getByText('R1', {exact:true}).click()
  await editor.getByRole('textbox', {name:'自定义变量名'}).fill('R1b')
  await editor.getByRole('button', {name:'应用到选中原子', exact:true}).click()
  await useStructure.click()
  await expect(input).toHaveValue(/R1b/)
  await draw.click()
  await expect(editor.getByTestId('canvas').getByText('R1b', {exact:true})).toBeVisible({timeout:15000})
})

test('结构编辑器支持自由输入任意自定义变量名并回写草稿与画布', async ({ page }) => {
  await openProject(page, '自由自定义变量')
  await uploadCsv(page, {
    name: 'custom-vars.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('id,SMILES\nM1,Cc1ncc(OC)cc1\nM2,CCc1ncc(OC)cc1\nM3,Cc1ncc(OCC)cc1\n'),
  })
  const draft = page.getByRole('region', {name: '基础马库什权利要求草稿'})
  await expect(draft.getByText('回拼一致 3 / 3', {exact:true})).toBeVisible({timeout:15000})

  // Open formula editor on 式（I-1）
  await draft.getByRole('button', {name: '编辑结构 式（I-1）', exact:true}).click()
  const editor = page.getByRole('dialog', {name: /编辑结构/})
  const save = editor.getByRole('button', {name: '保存并重新核算', exact:true})
  await expect(save).toBeEnabled({timeout:15000})

  const customInput = editor.getByRole('textbox', {name: '自定义变量名', exact:true})
  await expect(customInput).toBeVisible()

  // Click R1 on the Ketcher canvas to select it, then apply custom variable name "Y1"
  const canvas = editor.getByTestId('canvas')
  await canvas.getByText('R1', {exact:true}).first().click()
  await customInput.fill('Y1')
  await editor.getByRole('button', {name: '应用到选中原子', exact:true}).click()
  await expect(editor.getByText('已将选中位置设为 Y1', {exact:true})).toBeVisible()
  await expect(canvas.getByText('Y1', {exact:true})).toBeVisible()

  // Also rename R2 to "R1a" via preset chip
  await canvas.getByText('R2', {exact:true}).first().click()
  await editor.locator('.custom-var-presets').getByRole('button', {name: 'R1a', exact:true}).click()
  await expect(editor.getByText('已将选中位置设为 R1a', {exact:true})).toBeVisible()
  await expect(canvas.getByText('R1a', {exact:true})).toBeVisible()

  await save.click()
  await expect(editor).toHaveCount(0)
  await expect(draft.getByText('回拼一致 3 / 3', {exact:true})).toBeVisible({timeout:15000})
  await expect(draft.getByText('成文核对通过', {exact:true})).toBeVisible()
  await expect(draft.locator('.draft-line').filter({hasText: /Y1选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line').filter({hasText: /R1a选自/})).toHaveCount(1)

  // Re-open the editor and verify Y1 and R1a are restored cleanly (not raw * or .1001.)
  await draft.getByRole('button', {name: '编辑结构 式（I-1）', exact:true}).click()
  const editor2 = page.getByRole('dialog', {name: /编辑结构/})
  await expect(editor2.getByRole('button', {name: '保存并重新核算', exact:true})).toBeEnabled({timeout:15000})
  const canvas2 = editor2.getByTestId('canvas')
  await expect(canvas2.getByText('Y1', {exact:true})).toBeVisible()
  await expect(canvas2.getByText('R1a', {exact:true})).toBeVisible()
  await expect(canvas2.getByText('.1001.')).toHaveCount(0)

  // Clicking an existing custom variable (Y1) must highlight Y1 itself (green plate covers Y1 center) and allow renaming it!
  const y1Text = canvas2.getByText('Y1', {exact:true}).first()
  await y1Text.click()
  const y1Box = await y1Text.boundingBox()
  const greenPlateBox = await canvas2.evaluate(svg => {
    const plates = [...svg.querySelectorAll('rect, circle, path')]
      .filter(el => {
        const fill = (el.getAttribute('fill') || getComputedStyle(el).fill || '').toLowerCase()
        return fill.includes('57ff8f') || fill.includes('87, 255, 143') || fill.includes('49c26b') || fill.includes('50c878') || (fill.startsWith('rgb') && !fill.includes('0, 0, 0') && !fill.includes('255, 255, 255'))
      })
    if (!plates.length) return null
    const r = plates[plates.length - 1].getBoundingClientRect()
    return {x: r.x, y: r.y, width: r.width, height: r.height, fill: plates[plates.length - 1].getAttribute('fill')}
  })
  expect(greenPlateBox).not.toBeNull()
  const y1Cx = y1Box.x + y1Box.width / 2
  const y1Cy = y1Box.y + y1Box.height / 2
  expect(y1Cx).toBeGreaterThanOrEqual(greenPlateBox.x - 4)
  expect(y1Cx).toBeLessThanOrEqual(greenPlateBox.x + greenPlateBox.width + 4)
  expect(y1Cy).toBeGreaterThanOrEqual(greenPlateBox.y - 4)
  expect(y1Cy).toBeLessThanOrEqual(greenPlateBox.y + greenPlateBox.height + 4)

  // Rename Y1 -> Z1 right away and confirm R3a can also be clicked & renamed
  await editor2.getByRole('textbox', {name: '自定义变量名', exact:true}).fill('Z1')
  await editor2.getByRole('button', {name: '应用到选中原子', exact:true}).click()
  await expect(canvas2.getByText('Z1', {exact:true})).toBeVisible()

  await editor2.getByText('通过 SMILES 载入结构', {exact:true}).click()
  await editor2.getByLabel('结构 SMILES').fill('C(#C[*:1])c1c([*:2])c2cnc([*:3][*:5])[cH:1]c2n([*:4])c1=[O:2] |$;;;;;;;;;;;R3a;;;;;;$|')
  await editor2.getByRole('button', {name:'载入画布', exact:true}).click()
  const r3aText = canvas2.getByText('R3a', {exact:true}).first()
  await expect(r3aText).toBeVisible()
  await expect(canvas2.getByText('R3', {exact:true})).toBeVisible()
  await r3aText.click()
  const r3aBox = await r3aText.boundingBox()
  const r3aGreen = await canvas2.evaluate(svg => {
    const plates = [...svg.querySelectorAll('rect, circle, path')]
      .filter(el => {
        const fill = (el.getAttribute('fill') || getComputedStyle(el).fill || '').toLowerCase()
        return fill.includes('57ff8f') || fill.includes('87, 255, 143') || fill.includes('49c26b') || fill.includes('50c878') || (fill.startsWith('rgb') && !fill.includes('0, 0, 0') && !fill.includes('255, 255, 255'))
      })
    if (!plates.length) return null
    const r = plates[plates.length - 1].getBoundingClientRect()
    return {x: r.x, y: r.y, width: r.width, height: r.height}
  })
  expect(r3aGreen).not.toBeNull()
  expect(r3aBox.x + r3aBox.width / 2).toBeGreaterThanOrEqual(r3aGreen.x - 4)
  expect(r3aBox.x + r3aBox.width / 2).toBeLessThanOrEqual(r3aGreen.x + r3aGreen.width + 4)
  expect(r3aBox.y + r3aBox.height / 2).toBeGreaterThanOrEqual(r3aGreen.y - 4)
  expect(r3aBox.y + r3aBox.height / 2).toBeLessThanOrEqual(r3aGreen.y + r3aGreen.height + 4)
  await editor2.getByRole('textbox', {name: '自定义变量名', exact:true}).fill('R3b')
  await editor2.getByRole('button', {name: '应用到选中原子', exact:true}).click()
  await expect(canvas2.getByText('R3b', {exact:true})).toBeVisible()
})

test('在画布保存三个串联变量并按组确认歧义', async ({page}, testInfo) => {
  const name = '三个串联变量'
  await openProject(page, name)
  const id = await page.getByRole('option', {name, exact:true}).getAttribute('data-project')
  const root = '/api/projects/' + id
  const headers = {'X-Markush-Request': '1'}
  const imported = await page.request.post(root+'/imports', {headers, multipart:{file:{
    name:'chain.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OCCN)cc1\nC,Oc1ccc(OCCN)cc1\nD,Oc1ccc(OCCO)cc1\n'),
  }}})
  const {batch_id} = await imported.json()
  const saved = await page.request.post(root+'/revisions', {headers,data:{batch_id,stage:1,title:name,groups:[{
    name:'链',core:'Oc1ccc([*:3][*:8])cc1',assignments:{
      A:['R3=O([*:1])[*:3]','R8=NC[*:1]'], B:['R3=O([*:1])[*:3]','R8=NCC[*:1]'], C:['R3=O([*:1])[*:3]','R8=NCC[*:1]'],
      D:['R3=O([*:1])[*:3]','R8=OCC[*:1]'],
    },
  }]}})
  expect(saved.ok()).toBe(true)
  await page.reload()
  const draft = page.getByRole('region', {name:'基础马库什权利要求草稿'})
  await expect(draft.getByText('回拼一致 4 / 4', {exact:true})).toBeVisible({timeout:15000})
  const edit = draft.getByRole('button', {name:'编辑结构 式（I-1）',exact:true})
  await edit.click()
  const editor = page.getByRole('dialog', {name:/编辑结构/})
  const save = editor.getByRole('button', {name:'保存并重新核算',exact:true})
  await expect(save).toBeEnabled({timeout:15000})
  await editor.getByText('通过 SMILES 载入结构', {exact:true}).click()
  await editor.getByLabel('结构 SMILES').fill('Oc1ccc([*:3][*:8][*:9])cc1')
  await editor.getByRole('button', {name:'载入画布',exact:true}).click()
  const canvas = editor.getByTestId('canvas')
  for (const [site, label] of [['R8','R3a'],['R9','R3b']]) {
    await canvas.getByText(site, {exact:true}).first().click()
    await editor.getByRole('textbox', {name:'自定义变量名',exact:true}).fill(label)
    await editor.getByRole('button', {name:'应用到选中原子',exact:true}).click()
    await expect(canvas.getByText(label, {exact:true})).toBeVisible()
  }
  await save.click()
  await expect(editor).toHaveCount(0)
  await expect(draft.getByText('回拼一致 1 / 4', {exact:true})).toBeVisible({timeout:15000})
  const review = draft.getByRole('region', {name:'草稿待核对',exact:true})
  await expect(review.getByText('R3b 有 3 条待处理', {exact:true})).toBeVisible()
  await expect(review.getByText('3 条有多个可选切法。', {exact:true})).toBeVisible()
  const auditReason = review.getByText('请定义 R3b 的取值和连接端点。（2 处）', {exact:true})
  await expect(auditReason).toBeHidden()
  await expect(draft.locator('.draft-paper')).not.toContainText('请定义')
  await review.screenshot({path:testInfo.outputPath('chain-review-card.png')})
  await review.getByText('成文核对详情（2 处）', {exact:true}).click()
  await expect(auditReason).toBeVisible()
  const splitPath = '**/linked-r-splits'
  await page.route(splitPath, async route => {
    const body = route.request().postDataJSON()
    if (!body.ai_assign) {
      const response = await route.fetch()
      return route.fulfill({response,json:{...(await response.json()),ai_available:true}})
    }
    // Simulate WorkBuddy selecting one existing candidate and leaving the other group pending.
    const url = route.request().url()
    const request = {group:body.group,assignments:body.assignments}
    const candidates = await (await page.request.post(url,{headers,data:request})).json()
    const proposed = candidates.pending_groups[0]
    const selected = Object.fromEntries(proposed.ids.map(id=>[id,body.assignments[id]]))
    const preview = await (await page.request.post(url,{headers,data:{...request,assignments:selected,review_cut:proposed.cuts[0]}})).json()
    return route.fulfill({json:{assignments:preview.assignments,remaining_groups:1,
      recommendations:[{ids:proposed.ids,option:1}],summary:'保留靠近母核的一段。'}})
  })
  await review.getByRole('button', {name:'查看分组',exact:true}).click()
  const dialog = page.getByRole('dialog', {name:'设置相连变量拆分'})
  await dialog.getByText('待确认 3 条（2 组）', {exact:true}).click()
  await expect(dialog.getByRole('button', {name:'B、C · 2 种切法',exact:true})).toHaveAttribute('aria-expanded','true')
  await expect(dialog.getByRole('button', {name:'D · 2 种切法',exact:true})).toHaveAttribute('aria-expanded','false')
  await dialog.getByRole('button', {name:'生成 AI 批量建议',exact:true}).click()
  await expect(dialog.getByText(/建议 2 条（1 组）/)).toBeVisible()
  await expect(dialog.getByText('AI 建议切法 1', {exact:true})).toBeVisible()
  await expect(dialog.getByRole('button', {name:'保存并重新核算',exact:true})).toBeDisabled()
  await dialog.getByRole('button', {name:'应用这批建议',exact:true}).click()
  await expect(dialog.getByText('已应用 2 条 AI 建议，保存后更新草稿。', {exact:true})).toBeVisible()
  await expect(dialog.getByText('D', {exact:true})).toBeVisible()
  await dialog.getByRole('button', {name:'对此组采用切法 1',exact:true}).click()
  await expect(dialog.getByText('本组 1 / 1 条通过回拼校验。', {exact:true})).toBeVisible()
  await dialog.getByRole('button', {name:'保存并重新核算',exact:true}).click()
  await page.unroute(splitPath)
  await expect(draft.getByText('回拼一致 4 / 4', {exact:true})).toBeVisible({timeout:15000})
  await expect(draft.getByText('成文核对通过', {exact:true})).toBeVisible()
  await expect(review).toHaveCount(0)
  await edit.click()
  await expect(canvas.getByText('R3b', {exact:true})).toBeVisible({timeout:15000})
})

test('相连变量按位置一键拆分，同位置不同基团自动汇总并支持智能归属', async ({ page }) => {
  const name = '按位置拆分同位置异基团'
  await openProject(page, name)
  const project = await page.getByRole('option', {name, exact:true}).getAttribute('data-project')
  const root = '/api/projects/' + project
  const headers = {'X-Markush-Request': '1'}
  const csv = [
    'id,SMILES',
    'A1,Cc1ncc(NC2CCN(S(=O)(=O)C)CC2)cc1',
    'A2,Cc1ncc(OC2CCN(S(=O)(=O)C)CC2)cc1',
    'A3,Cc1ncc(N[C@H]2CCN(S(=O)(=O)c3ccccc3)C[C@H]2F)cc1',
    'A4,Cc1ncc(NC2CC3(CCN(C(=O)C4CC4)CC3)C2)cc1',
    'A5,Cc1ncc(NC2CCS(=O)(=O)CC2)cc1',
  ].join('\n')
  const upload = await page.request.post(root + '/imports', {
    headers,
    multipart: {file: {name: 'hetero.csv', mimeType: 'text/csv', buffer: Buffer.from(csv)}},
  })
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const decResp = await page.request.post(root + '/batches/' + batch_id + '/decompose', {
    headers,
    data: {core: 'Cc1ncc([*:3])cc1'},
  })
  const {job_id: decJob} = await decResp.json()
  let decResult = null
  for (let i = 0; i < 60; i++) {
    const j = await (await page.request.get(root + '/jobs/' + decJob)).json()
    if (j.status === 'done') { decResult = j.result; break }
    await page.waitForTimeout(100)
  }
  const saved = await page.request.post(root + '/revisions', {
    headers,
    data: {batch_id, stage: 1, title: name, groups: decResult.groups},
  })
  expect(saved.ok()).toBe(true)
  const {revision_id: rev1, job_id: covJob} = await saved.json()
  for (let i = 0; i < 60; i++) {
    const j = await (await page.request.get(root + '/jobs/' + covJob)).json()
    if (j.status === 'done') break
    await page.waitForTimeout(100)
  }

  // Edit core to link R3-R5 and let the default position rule cover all five structures.
  const edited = await page.request.post(root + '/revisions/' + rev1 + '/core', {
    headers,
    data: {group: decResult.groups[0].name, replacement: 'Cc1ncc([*:3][*:5])cc1', format: 'smiles'},
  })
  expect(edited.ok()).toBe(true)
  const {job_id: covJob2} = await edited.json()
  for (let i = 0; i < 60; i++) {
    const j = await (await page.request.get(root + '/jobs/' + covJob2)).json()
    if (j.status === 'done') break
    await page.waitForTimeout(100)
  }

  await page.reload()
  const draft = page.getByRole('region', {name: /基础.*权利要求草稿/})
  await expect(draft.getByText('回拼一致 5 / 5', {exact:true})).toBeVisible({timeout:15000})
  await expect(draft.getByText('成文核对通过', {exact:true})).toBeVisible()
  await expect(draft.locator('.draft-line.limit').filter({hasText: /R3选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line.limit').filter({hasText: /R5选自/})).toHaveCount(1)

  // Open 调整切分位置 -> position tab is active by default, showing multi-group summaries
  await draft.getByRole('button', {name: '调整切分位置', exact:true}).click()
  const dialog = page.getByRole('dialog', {name: '设置相连变量拆分', exact:true})
  await expect(dialog.getByRole('tab', {name: '按位置拆分（推荐）', exact:true})).toHaveAttribute('aria-selected', 'true')
  await expect(dialog.getByText(/含 1 条 2 段片段、4 条 3\+ 段片段/)).toBeVisible()

  // Switch in 1 click to 切在第 1 个基团段后 (captures both -NH- and -O- into R3!)
  await dialog.getByRole('radio', {name: /切在第 1 个基团段后/}).click()
  await expect(dialog.getByText('R3 位置汇总（共 2 种）')).toBeVisible()
  await dialog.getByRole('button', {name: '按此位置一键拆分 5 条', exact:true}).click()
  await expect(dialog.getByRole('status')).toContainText('汇总 2 种 R3')

  await dialog.getByRole('radio', {name: /切在第 1 个环系后/}).click()
  await dialog.getByRole('button', {name: '按此位置一键拆分 4 条', exact:true}).click()
  await expect(dialog.getByText('待确认 1 条（1 组）', {exact:true})).toBeVisible()
  await dialog.getByRole('tab', {name: '按相同片段拆分', exact:true}).click()
  await expect(dialog.getByText(/全部 5 条分子已完成拆分/)).toBeVisible()
  await dialog.getByRole('tab', {name: '按位置拆分（推荐）', exact:true}).click()
  await dialog.getByText('待确认 1 条（1 组）', {exact:true}).click()
  await expect(dialog.getByText('A5', {exact:true})).toBeVisible()
  await dialog.getByRole('button', {name: '对此组采用该切法', exact:true}).click()
  await expect(dialog.getByText('本组 1 / 1 条通过回拼校验。', {exact:true})).toBeVisible()

  // Also test 一键智能归属 with preference note
  await dialog.getByLabel('多段归属偏好', {exact:true}).fill('连接基和第一个环归 R3，外侧基团归 R5')
  await dialog.getByRole('button', {name: '一键智能归属', exact:true}).click()
  await expect(dialog.getByRole('status')).toContainText('2 段直接对应 1 条，3+ 段归属 4 条')

  await dialog.getByRole('button', {name: '保存并重新核算', exact:true}).click()
  await expect(dialog).toHaveCount(0)
  await expect(draft.getByText('回拼一致 5 / 5', {exact:true})).toBeVisible({timeout:15000})
  await expect(draft.getByText('成文核对通过', {exact:true})).toBeVisible()
})





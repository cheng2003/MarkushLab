import {openDraftAction,openProject,importDraft,openAdvanced,openSystemPaper,openScaffold,expandSystemPaper,enableMockModelUI,openNewProject,openApproval} from './fixtures/project.js'
import { test, expect } from '@playwright/test'
import { coreEdit } from './stage1-actions.js'
import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

async function confirmImpact(page, text) {
  const dialog = page.getByRole('dialog', {name:'核对保存影响'})
  await expect(dialog).toContainText(text)
  const applied = page.waitForResponse(r=>r.url().endsWith('/changes/apply') && r.request().method()==='POST')
  await dialog.getByRole('button', {name:'确认并保存待核对稿'}).click()
  expect((await applied).status()).toBe(202)
  await expect(dialog).toBeHidden()
}

const fixturePath = filename => fileURLToPath(new URL('../../tests/fixtures/stage1/' + filename, import.meta.url))
const coverageStat = page => page.locator('.stat').filter({hasText:'整稿还原'})
const coverageCount = page => coverageStat(page).locator('strong')

async function adoptScheme(page, card, label, {slowRefresh=false}={}) {
  await card.getByRole('button', { name: `预览${label}草稿`, exact: true }).click()
  const modal = page.getByRole('dialog', { name: `${label}预览`, exact: true })
  await expect(modal).toBeVisible()
  const adopt = modal.getByRole('button', { name: '采用为当前草稿', exact: true })
  if (slowRefresh) {
    let release
    const held = new Promise(resolve => { release=resolve })
    const refresh = page.waitForRequest('**/workspace', {timeout:10000})
    await page.route('**/workspace', async route => {
      await held
      await route.continue()
    }, {times:1})
    try {
      await adopt.click()
      await refresh
      // Until the new head is read back, navigating would send the previous head.
      await expect(modal.getByRole('button',{name:'正在采用…',exact:true})).toBeDisabled({timeout:2000})
    } finally { release() }
  } else await adopt.click()
  await expect(modal).toHaveCount(0)
  await compareSavedSchemes(page)
  await expandSystemPaper(page)
}

async function openFullRules(page) {
  await openAdvanced(page)
  const button = page.getByRole('button', {name:'编辑通式与组合规则', exact:true})
  await button.click()
}

test('工作台不展示意见反馈，也不请求反馈列表', async ({page}) => {
  const requests=[]
  page.on('request',request=>{if(request.url().includes('/api/feedback'))requests.push(request.url())})
  await page.goto('/')
  await page.getByLabel('账号', {exact:true}).fill('browser-admin')
  await page.getByLabel('密码', {exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await page.getByRole('button', {name:'登录',exact:true}).click()
  await expect(page.getByRole('button',{name:'账户菜单'})).toBeVisible()
  await expect(page.getByRole('button',{name:'意见反馈'})).toHaveCount(0)
  expect(requests).toEqual([])
})

async function uploadCsv(page, file) {
  await importDraft(page,file)
  await expandSystemPaper(page)
}

test('可在原项目加载时新建项目，并可确认删除已有草稿的项目', async ({page}) => {
  await openProject(page, '临时项目 A')
  await expect(page.getByRole('heading',{name:'临时项目 A',exact:true})).toBeVisible()
  const projectPicker = page.getByRole('button',{name:'切换项目',exact:true})
  const first = (await (await page.request.get('/api/projects')).json()).find(p=>p.name==='临时项目 A').id
  const createDialog = page.getByRole('dialog',{name:'新建项目'})
  const create = createDialog.getByRole('button',{name:'创建项目',exact:true})
  await openNewProject(page)
  await createDialog.getByLabel('项目名称').fill('   ')
  await create.click()
  await expect(createDialog.getByRole('alert')).toHaveText('请输入项目名称。')
  await createDialog.getByLabel('项目名称').fill('临时项目 B')
  await create.click()
  await expect(page.getByRole('heading',{name:'临时项目 B',exact:true})).toBeVisible()

  let releaseDetails, detailsRequested
  const detailsWait = new Promise(resolve => { releaseDetails = resolve })
  const requested = new Promise(resolve => { detailsRequested = resolve })
  const detailPath = '**/api/projects/'+first+'/workspace'
  await page.route(detailPath, async route => { detailsRequested(); await detailsWait; await route.continue() })
  await projectPicker.click()
  await page.getByRole('dialog',{name:'切换项目'}).getByRole('button',{name:/临时项目 A/}).click()
  await requested
  try {
    await openNewProject(page)
    await expect(create).toBeEnabled()
    await createDialog.getByLabel('项目名称').fill('待删除的临时项目 C')
    await create.click()
    await expect(page.getByRole('heading',{name:'待删除的临时项目 C',exact:true})).toBeVisible()
  } finally {
    const oldDetail = page.waitForResponse(response => response.url().endsWith('/api/projects/'+first+'/workspace'))
    releaseDetails()
    await oldDetail
    await page.unroute(detailPath)
  }

  const importer = page.getByLabel('导入清单')
  await expect(importer).toBeEnabled()
  await importer.setInputFiles(fixturePath('01_correlated_sites.csv'))
  const action = name => page.getByRole('button',{name,exact:true})
  await action('全自动生成').click()
  await page.getByRole('radio',{name:'系列分组',exact:true}).check()
  await action('生成候选通式').click()
  await action('核对整套分组').click()
  await action('创建基础稿').click()
  await expect(page.getByRole('table',{name:'取代基结构矩阵'})).toBeVisible()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  await expect(coverageCount(page)).toHaveText('3 / 3')
  await expect(importer).toHaveCount(0)
  await expect(page.getByRole('button',{name:'导入新批次',exact:true})).toHaveCount(0)
  await page.getByRole('button',{name:'项目管理',exact:true}).click()
  await expect(page.getByRole('button',{name:'成员权限',exact:true})).toHaveCount(0)
  const remove = page.getByRole('button',{name:'删除项目',exact:true})
  const deletion = page.getByRole('dialog',{name:'删除项目'})
  await remove.click()
  await expect(deletion).toContainText('待删除的临时项目 C')
  await deletion.getByRole('button',{name:'取消',exact:true}).click()
  await expect(page.getByRole('heading',{name:'待删除的临时项目 C',exact:true})).toBeVisible()
  await page.getByRole('button',{name:'项目管理',exact:true}).click()
  await remove.click()
  await deletion.getByRole('button',{name:'确认删除',exact:true}).click()
  await expect(page.getByText('项目已删除。',{exact:true})).toBeVisible()
  await expect(page.getByRole('heading',{name:'临时项目 B',exact:true})).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading',{name:'临时项目 B',exact:true})).toBeVisible()
  await projectPicker.click()
  const picker = page.getByRole('dialog',{name:'切换项目'})
  await expect(picker.getByRole('button',{name:/临时项目 B/})).toBeVisible()
  await expect(picker.getByRole('button',{name:/待删除的临时项目 C/})).toHaveCount(0)
})

test('浏览器中编辑结构、核算并导出草稿', async ({ page }, testInfo) => {
  const errors = []
  page.on('pageerror', error => { errors.push(error.message); console.error(error.stack) })
  await openProject(page, '合成案例 · 吡啶系列')
  await expect(page.getByRole('heading',{name:'合成案例 · 吡啶系列',exact:true})).toBeVisible()
  const nav = page.getByRole('navigation',{name:'项目工作台'})
  await expect(nav.getByRole('button')).toHaveCount(3)
  for(const name of ['基础通式','分层撰写','现有技术对照'])await expect(nav.getByRole('button',{name,exact:true})).toBeVisible()
  await expect(page.getByRole('combobox',{name:'候选比较模型'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'加载合成样例',exact:true})).toHaveCount(0)
  await importDraft(page, {name:'synthetic-pyridines.csv',mimeType:'text/csv',
    buffer:Buffer.from('no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n')})
  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:18000})
  await expect(page.getByRole('heading',{name:'候选骨架',exact:true})).toHaveCount(0)
  await expect(page.locator('.stats-grid')).not.toContainText('固定结构')
  await openApproval(page)
  await expect(page.getByRole('button',{name:'带差异确认',exact:true})).toBeEnabled()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  await openFullRules(page)
  const draft = page.getByRole('dialog', {name:'编辑基础 Markush规则',exact:true})
  await draft.getByText('比较候选通式',{exact:true}).click()
  await expect(draft.getByText(/还原 3\/3 · /)).toHaveCount(2)
  await draft.getByRole('button', {name:'使用候选 C1-B',exact:true}).click()
  await expect(draft.getByRole('button', {name:'使用候选 C1-B',exact:true})).toBeDisabled()
  await draft.getByText('逐个分子设置取代基 · 3 条',{exact:true}).click()
  await expect(draft.getByRole('textbox', {name:'分子 1 的取代基'})).toBeVisible()
  await draft.getByRole('button', {name:'另存新版本并核验',exact:true}).click()
  const impact = page.getByRole('dialog',{name:'核对保存影响'})
  await expect(impact).toContainText('还原一致 3 → 3 / 3')
  await expect(impact).toContainText('请确认归组')
  await impact.getByRole('button',{name:'确认并保存待核对稿'}).click()
  await expect(draft).toBeHidden()
  await openApproval(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const coreDetails = page.locator('.structure-smiles').filter({hasText:'骨架 SMILES'})
  await expect(coreDetails.locator('code')).toBeHidden()
  await coreDetails.getByText('骨架 SMILES',{exact:true}).click()
  await expect(coreDetails.locator('code')).toBeVisible()
  await expect(coreDetails.getByText('c1cc([*:2])cc([*:1])n1',{exact:true})).toBeVisible()
  await coreDetails.getByText('骨架 SMILES',{exact:true}).click()
  await expect(coreDetails.locator('code')).toBeHidden()
  await expect(coverageStat(page)).toHaveAttribute('title','逐个分子还原一致',{timeout:18000})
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
  await page.getByRole('button', {name:'带差异确认',exact:true}).click()
  await page.getByRole('checkbox',{name:/已知悉以上差异/}).check()
  await page.getByRole('dialog').getByRole('button', {name:'确认并进入分层撰写',exact:true}).click()
  await expect(page.getByRole('heading',{name:'参考专利与本案依据',exact:true})).toBeVisible({timeout:12000})
  await page.reload()
  await expect(page.getByRole('heading', {name:'合成案例 · 吡啶系列',exact:true})).toBeVisible()
  await expect(page.getByRole('heading',{name:'参考专利与本案依据',exact:true})).toBeVisible()
  await nav.getByRole('button',{name:'基础通式',exact:true}).click()
  await openApproval(page)
  await expect(page.getByText('带差异确认', {exact:true})).toBeVisible({timeout:12000})
  const download = page.waitForEvent('download')
  await page.getByRole('link', {name:/^导出.*Word$/}).click()
  expect((await download).suggestedFilename()).toMatch(/markush-.*\.docx$/)
  await page.screenshot({path:testInfo.outputPath('workbench.png'),fullPage:true})
  await page.getByRole('button',{name:'版本记录',exact:true}).click()
  await expect(page.locator('.list-link').filter({hasText:'带差异确认'})).toHaveCount(1)
  await page.getByRole('button',{name:'审核意见',exact:true}).click()
  await expect(page.getByRole('heading',{name:'审核意见库',exact:true})).toBeVisible()
  await page.getByRole('button', {name:'生成审核资料',exact:true}).click()
  await expect(page.getByLabel('WorkBuddy 提示词')).toBeVisible()
  await expect(page.getByLabel('WorkBuddy 提示词')).toHaveValue(/C1-B/)
  await page.getByLabel('粘贴建议 JSON').fill(JSON.stringify({suggestions:[{
    severity:'info', text:'请优先复核候选 C1。', candidate_id:'C1', evidence_ids:[],
  }]}))
  await page.getByRole('button', {name:'导入审核意见',exact:true}).click()
  await expect(page.getByText('请优先复核候选 C1。')).toBeVisible()

  await openNewProject(page)
  await page.getByLabel('项目名称',{exact:true}).fill('合成案例 · 对齐核查')
  await page.getByRole('button',{name:'创建项目',exact:true}).click()
  await expect(page.getByText('导入后保存在当前项目。',{exact:false})).toBeVisible()
  await importDraft(page, fixturePath('06_alignment_ambiguity.csv'))
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await openFullRules(page)
  await draft.getByText('为选中分子另设通式',{exact:true}).click()
  await draft.getByRole('checkbox',{name:'A-01',exact:true}).check()
  await draft.getByLabel('新分组骨架 SMILES').fill('c1ccccc1')
  await draft.getByRole('button',{name:'预览所选分子',exact:true}).click()
  await draft.getByText('查看失败结构或对齐位置', {exact:true}).click()
  const molecule = draft.getByRole('img', {name:'分子 A-01 的对齐结构',exact:true})
  await expect(molecule).toHaveAttribute('src', /monochrome=true/)
  await draft.getByRole('button', {name:'查看对齐 1',exact:true}).click()
  await expect(molecule).toHaveAttribute('src', /highlight=/)
  const firstAlignment = await molecule.getAttribute('src')
  await draft.getByRole('button', {name:'查看对齐 2',exact:true}).click()
  await expect(molecule).not.toHaveAttribute('src', firstAlignment)
  await expect(draft.getByRole('button',{name:'采用新分组',exact:true})).toBeDisabled()
  expect(errors).toEqual([])
})

test('上传 120 条合成结构并核算完整覆盖', async ({ page }) => {
  await openProject(page, '合成案例 · 六个系列')
  await uploadCsv(page, fixturePath('11_panel_120.csv'))
  const batch = page.locator('.stats-grid')
  await expect(page.locator('.draft-preview').getByRole('button',{name:/^式（I-/})).toHaveCount(6,{timeout:15000})
  await expect(batch).toContainText('输入条数')
  await expect(batch.locator('strong').first()).toHaveText('120')
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  const grouped = page.getByRole('article',{name:'分组通式',exact:true})
  await expect(grouped).toContainText('6 套带变量通式')
  await expect(grouped).toContainText('还原一致 120 / 120')
  const groups = grouped.getByRole('list',{name:'分组通式结构'})
  await expect(groups.getByRole('button',{name:/^查看结构原图 /})).toHaveCount(6)
  const lastGroup = groups.getByRole('button',{name:'查看结构原图 式（I-6）',exact:true})
  await expect.poll(()=>lastGroup.locator('img').evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  await lastGroup.click()
  const original = page.getByRole('dialog',{name:'分组通式 式（I-6）原图',exact:true})
  await expect(original.getByRole('img')).toBeVisible()
  await expect(original.getByRole('button',{name:/编辑|保存/})).toHaveCount(0)
  await original.getByRole('button',{name:'关闭',exact:true}).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('link',{name:/^导出.*Word$/})).toBeVisible()
})

test('自动展示通过还原的完整分组，未归组输入只在基础草稿中保留', async ({page}) => {
  const name = '合成案例 · 自动归组'
  const project = await openProject(page,name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const csv = Buffer.from('id,SMILES\nA,Cc1ccc(F)c(-c2ccccn2)c1\nB,CCc1ccc(F)c(-c2ccccn2)c1\nC,Cc1ccc(Br)c(-c2ccccn2)c1\nD,Cc1ccc(Cl)c(-c2ccccn2)c1\nE,CCc1ccc(Cl)c(-c2ccccn2)c1\n')
  const imported = await page.request.post(root+'/imports',{headers,multipart:{file:{name:'merge.csv',mimeType:'text/csv',buffer:csv}}})
  const {batch_id} = await imported.json()
  const {records} = await (await page.request.get(root+'/batches/'+batch_id)).json()
  const groups = [{name:'系列一',core:'Fc1ccc([*:1])cc1-c1ccccn1',assignments:{A:['C[*:1]'],B:['CC[*:1]']}},
    {name:'系列二',core:'Clc1ccc([*:1])cc1-c1ccccn1',assignments:{D:['C[*:1]'],E:['CC[*:1]']}},
    {name:'单独录入',core:records[2].key,assignments:{C:[]}}]
  const response = await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups}})
  expect(response.ok()).toBe(true)
  const {revision_id:before} = await response.json()
  await page.reload()
  await compareSavedSchemes(page)
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  const comparison = page.getByRole('region',{name:'基础通式方案'})
  const grouped = comparison.getByRole('article',{name:'分组通式',exact:true})
  const primary = comparison.getByRole('article',{name:'单一通式',exact:true})
  await expect(grouped).toContainText('1 个固定结构')
  await expect(comparison.getByRole('button',{name:/归并|另存/})).toHaveCount(0)
  await primary.getByRole('button',{name:'尝试生成单一通式',exact:true}).click()
  await expect(primary.getByRole('button',{name:'预览单一通式草稿',exact:true})).toBeVisible()
  await expect(comparison.locator('.design-primary')).toContainText('保留更多共同环系')
  await expect(comparison.locator('.design-primary')).toContainText('1 种输入以外的结构')
  await adoptScheme(page, primary, '单一通式')
  await expect(primary).toContainText('当前编辑')
  await openApproval(page)
  await page.getByRole('button',{name:'带差异确认',exact:true}).click()
  await page.getByRole('checkbox',{name:/已知悉以上差异/}).check()
  await page.getByRole('dialog').getByRole('button',{name:'确认并进入分层撰写'}).click()
  await expect(page.getByRole('heading',{name:'参考专利与本案依据',exact:true})).toBeVisible()
  await page.getByRole('navigation',{name:'项目工作台'}).getByRole('button',{name:'基础通式',exact:true}).click()
  await compareSavedSchemes(page)
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  await expect(grouped).toContainText('2 套带变量通式')
  await expect(grouped).toContainText('还原一致 5 / 5')
  await adoptScheme(page, grouped, '分组通式')
  const draft = page.getByRole('region',{name:'基础权利要求草稿'})
  await expect(draft.locator('.draft-formula')).toHaveCount(2)
  await expect(draft.getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',
    root+'/revisions/'+before+'/word?system_only=true&chemdraw=true&image_fallback=true')
  const source = await (await page.request.get(root+'/revisions/'+before)).json()
  expect(source.revision.data.groups).toHaveLength(3)
})

test('自动保留两个固定环并导出桥接组合', async ({ page }, testInfo) => {
  await openProject(page, '两个固定环与可变连接链')
  const csv = Buffer.from('id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO\n')
  await uploadCsv(page, {name:'two-rings.csv', mimeType:'text/csv', buffer:csv})
  await expect(coverageCount(page)).toHaveText('4 / 4', {timeout:15000})
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  const base = page.getByRole('article',{name:'分组通式',exact:true})
  await expect(base).toContainText('1 个固定结构')
  await page.getByRole('button',{name:'式（I-1）',exact:true}).click()
  const formula = page.getByRole('img',{name:'通式骨架',exact:true})
  await expect.poll(()=>formula.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  const substitutions = page.getByRole('region',{name:'通式取代基'})
  await expect(substitutions.getByText('已列取值',{exact:true})).toBeVisible()
  await expect(substitutions.getByText('取值组合（3 组）',{exact:true})).toBeHidden()
  await substitutions.locator(':scope > details > summary').click()
  await expect(substitutions.getByText('取值组合（3 组）',{exact:true})).toBeVisible()
  await expect(substitutions.locator('.substituent strong')).toHaveText(['R1、R2'])
  await expect(substitutions.locator('.substituent span')).toHaveText('CH₂')
  await expect(substitutions.locator('.substituent img')).toHaveCount(0)
  await substitutions.getByLabel('查看取代基组合', { exact: true }).selectOption('1')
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
  await page.getByRole('link',{name:/^导出.*Word$/}).click()
  await (await download).saveAs(testInfo.outputPath('bridge-two-rings.docx'))
})

test('正文片段直接绘制通式，编辑后用同一版本核算和导出', async ({ page }, testInfo) => {
  const pageErrors = []
  page.on('pageerror', error => pageErrors.push(error.message))
  await openProject(page, '合成案例 · 图文草稿编辑')
  await uploadCsv(page, {name:'editable-bridge.csv', mimeType:'text/csv', buffer:Buffer.from(
    'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\n')})
  const draft = page.getByRole('region',{name:'基础权利要求草稿'})
  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
  await expect(draft.getByText('结构核对记录',{exact:true})).toHaveCount(0)
  await expect(draft.getByRole('img',{name:'式（I-1）结构式'})).toBeVisible()
  const editableWord = draft.getByRole('link',{name:/^导出.*Word$/})
  await expect(editableWord).toBeEnabled()
  const oldWordUrl = await editableWord.getAttribute('href')
  await expect(draft.getByRole('link',{name:/导出.*Word/})).toHaveCount(1)
  const wordRoute = /\/word\?system_only=true&chemdraw=true&image_fallback=true$/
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
  const firstReference = draft.locator('.draft-line button[data-text-fragment="CH₂"]')
  await expect(firstReference).toHaveText('CH₂')
  await expect(draft.locator('.draft-line button[data-fragment="片段 A1"] img')).toBeVisible()
  await expect(draft.locator('.draft-line').filter({hasText:/连接R1、R2的基团选自.*波浪线端自左至右依次连接R1、R2/})).toHaveCount(1)
  await expect(firstReference).not.toContainText('a1')
  await expect(draft.locator('.draft-line').filter({hasText:/片段 A\d+/})).toHaveCount(0)
  await firstReference.click()
  const editor = page.getByRole('dialog', { name: '编辑结构 · CH₂', exact: true })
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
  const undo = editor.getByRole('button',{name:/^(?:撤销|Undo)(?:\s|$)/})
  const redo = editor.getByRole('button',{name:/^(?:重做|Redo)(?:\s|$)/})
  await expect(undo).toBeDisabled()
  await expect(redo).toBeDisabled()
  await page.keyboard.press('Control+z')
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
  await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  const smiles = editor.getByLabel('结构 SMILES')
  const load = editor.getByRole('button',{name:'载入画布'})
  const original = await smiles.inputValue()
  await smiles.fill('CC(C)(O)[*:4]')
  await load.click()
  await expect(waves).toHaveCount(0)
  await expect(canvas.getByText('R4',{exact:true})).toBeVisible()
  await undo.click()
  await expect(waves).toHaveCount(2)
  await expect(undo).toBeDisabled()
  await redo.click()
  await expect(waves).toHaveCount(0)
  await expect(canvas.getByText('R4',{exact:true})).toBeVisible()
  await save.click()
  await expect(editor.getByRole('alert')).toContainText('必须保留原有的连接端点编号')
  await expect(editableWord).toHaveAttribute('href',oldWordUrl)

  await smiles.fill(original)
  await load.click()
  await expect(load).toBeEnabled()
  await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  await editor.getByTestId('O-button').click()
  const atoms = canvas.getByTestId('atom')
  await expect(atoms).toHaveCount(3)
  // Closing the SMILES sidebar resizes the canvas. Wait for the two bonds'
  // shared carbon to stay at the same screen position across frames.
  const readCarbon = () => canvas.evaluate(async svg=>{
    await new Promise(requestAnimationFrame)
    const bonds = [...svg.querySelectorAll('path[stroke="#000000"]:not([data-fragment-attachment])')]
    if (bonds.length!==2) throw new Error('Expected two bonds in the loaded one-carbon fragment')
    const points = bonds.map(path=>[0,path.getTotalLength()].map(length=>path.getPointAtLength(length).matrixTransform(path.getScreenCTM())))
    const meeting = points[0].find(p=>points[1].some(q=>Math.hypot(p.x-q.x,p.y-q.y)<0.5))
    if (!meeting) throw new Error('The fragment bonds do not meet')
    return {x:meeting.x,y:meeting.y}
  })
  let carbon = await readCarbon()
  await expect.poll(async()=>{
    const previous = carbon
    carbon = await readCarbon()
    return carbon.x===previous.x && carbon.y===previous.y
  }, {message:'The fragment bond intersection should be stable before clicking'}).toBe(true)
  await page.mouse.click(carbon.x,carbon.y)
  await expect(waves).toHaveCount(2)
  const oxygen = canvas.getByTestId('atom').filter({hasText:/^O$/})
  await expect(oxygen).toBeVisible()
  await expect(atoms).toHaveCount(3)
  await page.keyboard.press('Control+z')
  await expect(oxygen).toHaveCount(0)
  await expect(waves).toHaveCount(2)
  await redo.click()
  await expect(oxygen).toBeVisible()
  await editor.screenshot({path:testInfo.outputPath('direct-editor.png')})
  await save.click()
  const impact = page.getByRole('dialog',{name:'核对保存影响'})
  await expect(impact).toContainText('还原一致 3 → 2 / 3')
  await page.keyboard.press('Escape')
  await expect(impact).toBeHidden()
  await expect(oxygen).toBeVisible()
  await expect(editableWord).toHaveAttribute('href',oldWordUrl)
  await save.click()
  await expect(impact).toContainText('还原一致 3 → 2 / 3')
  await impact.getByRole('button',{name:'确认并保存待核对稿'}).click()
  await expect(editor).toHaveCount(0)
  await expect(editableWord).not.toHaveAttribute('href',oldWordUrl)
  await expect(coverageCount(page)).toHaveText('2 / 3')
  const editedText = draft.locator('.draft-line button[data-text-fragment="O"]')
  await expect(editedText).toHaveText('O')
  await expect(firstReference).toHaveCount(0)
  await editedText.click()
  const reopened = page.getByRole('dialog', { name: '编辑结构 · O', exact: true })
  const editedFigure = reopened.getByRole('img', { name: '编辑前的片段结构图' })
  await expect(editedFigure).toBeVisible()
  const editedSource = await editedFigure.getAttribute('src')
  await reopened.getByRole('button', { name: '取消', exact: true }).click()
  expect(new URL(editedSource,page.url()).searchParams.get('smiles')).toBe('O([*:1])[*:2]')
  const wordDownload = page.waitForEvent('download')
  await draft.getByRole('link',{name:/^导出.*Word$/}).click()
  await (await wordDownload).saveAs(testInfo.outputPath('edited-stage1.docx'))
  await draft.screenshot({path:testInfo.outputPath('document-preview.png')})
  await openApproval(page)
  await expect(page.getByRole('button',{name:'带差异确认',exact:true})).toBeEnabled()
})

test('通式和固定结构可直接编辑并分别生成新版本', async ({ page }) => {
  await openProject(page, '合成案例 · 通式和固定结构图')
  await uploadCsv(page, {name:'core-and-fixed.csv', mimeType:'text/csv', buffer:Buffer.from(
    'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO\n')})
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('4 / 4', {timeout:15000})
  const wordExport = draft.getByRole('link',{name:/^导出.*Word$/})

  async function replaceFromDrawing(label, transform, count) {
    const molecule=page.getByLabel('选择分子',{exact:true})
    await molecule.selectOption('B')
    const previous = await wordExport.getAttribute('href')
    await draft.getByRole('button',{name:'编辑结构 '+label,exact:true}).click()
    const editor = page.getByRole('dialog',{name:'编辑结构 · '+label,exact:true})
    const save = editor.getByRole('button',{name:'保存并重新核算'})
    await expect(save).toBeEnabled({timeout:15000})
    await expect(editor.getByRole('button',{name:/^(?:撤销|Undo)(?:\s|$)/})).toBeDisabled()
    await page.keyboard.press('Control+z')
    const input = editor.getByLabel('结构 SMILES')
    await expect(input).toBeHidden()
    await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
    const replacement = transform(await input.inputValue())
    await input.fill(replacement)
    await editor.getByRole('button',{name:'载入画布'}).click()
    await save.click()
    const decision = page.getByRole('dialog',{name:'核对母核变化'})
    await expect(decision).toContainText('→ '+count+' / 4')
    await decision.getByRole('button',{name:'按画布保存待核对稿'}).click()
    await expect(editor).toHaveCount(0)
    await expect(wordExport).not.toHaveAttribute('href',previous)
    await expect(molecule).toHaveValue('B')
    await expect(draft.locator('.draft-paper')).toBeVisible()
    await expect(coverageCount(page)).toHaveText(`${count} / 4`)
  }
  await replaceFromDrawing('式（I-1）', source=>source.replace('F','Cl'), 1)
  await replaceFromDrawing('化合物（F1）', ()=> 'CC(=O)NCCF', 0)
  await expect(draft.getByRole('img',{name:'化合物（F1）结构式',exact:true})).toHaveAttribute('src',/NCCF/)
})

test('画布工具栏可缩放、打开、另存、擦除和清空，撤销恢复原分子', async ({page}, testInfo) => {
  test.setTimeout(35000)
  await page.setViewportSize({width:1920,height:1080})
  await openProject(page, '合成案例 · 画布工具栏')
  await uploadCsv(page, {name:'toolbar.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nA,CC(=O)NCCF\n')})
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('1 / 1')
  await draft.getByRole('button',{name:'编辑结构 化合物（F1）',exact:true}).click()
  const editor = page.getByRole('dialog',{name:'编辑结构 · 化合物（F1）',exact:true})
  const canvas = editor.getByTestId('canvas')
  const fluorine = canvas.getByTestId('atom').filter({hasText:/^F$/})
  const undo = editor.getByRole('button',{name:/^(?:撤销|Undo)(?:\s|$)/})
  const redo = editor.getByRole('button',{name:/^(?:重做|Redo)(?:\s|$)/})
  await expect(fluorine).toBeVisible()
  await expect(editor.getByRole('button',{name:/^单键(?:\s|$)/})).toBeVisible()
  await expect(editor.getByRole('button',{name:/^标记 R 位/})).toBeVisible()
  await expect(editor.getByRole('button',{name:/S-Group|Arrow|3D Viewer|Aromatize|Macromolecules/i})).toHaveCount(0)
  await editor.getByRole('button',{name:/^单键(?:\s|$)/}).hover()
  await expect(editor.locator('.drawing-tool-hint')).toContainText('单键')
  await editor.screenshot({path:testInfo.outputPath('editor-simplified-toolbar.png')})

  const labelWidth = () => fluorine.evaluate(atom=>atom.getBoundingClientRect().width)
  const originalWidth = await labelWidth()
  const zoomMenu = editor.getByTestId('zoom-selector').filter({visible:true})
  await zoomMenu.click()
  await page.getByTestId('zoom-in').filter({visible:true}).click()
  await expect.poll(labelWidth).toBeGreaterThan(originalWidth)
  await page.getByTestId('zoom-out').filter({visible:true}).click()
  await expect.poll(labelWidth).toBeCloseTo(originalWidth, 1)
  const zoomButton = await zoomMenu.boundingBox()
  await page.mouse.click(zoomButton.x+zoomButton.width/2, zoomButton.y+zoomButton.height/2)
  await expect(page.getByTestId('zoom-in').filter({visible:true})).toHaveCount(0)
  await editor.getByRole('button',{name:'适应画布',exact:true}).click()
  await expect(fluorine).toBeVisible()
  await expect.poll(labelWidth).toBeGreaterThan(originalWidth)
  await expect(zoomMenu).toContainText('150%')
  await expect(undo).toBeDisabled()

  await editor.getByRole('button',{name:/^打开结构文件(?:\s|$)/}).click()
  await expect(page.getByText('Open structure',{exact:true})).toBeVisible()
  await page.getByTestId('close-window-button').filter({visible:true}).click()
  await editor.getByRole('button',{name:/^另存为结构文件(?:\s|$)/}).click()
  await expect(page.getByText('Save Structure',{exact:true})).toBeVisible()
  const structureDownload = page.waitForEvent('download')
  await page.getByRole('button',{name:'Save',exact:true}).click()
  const savedStructure = await structureDownload
  expect(savedStructure.suggestedFilename()).toMatch(/\.mol$/)
  expect(await readFile(await savedStructure.path(),'utf8')).toMatch(/M  END/)
  await expect(page.getByText('Save Structure',{exact:true})).toBeHidden()

  await editor.getByRole('button',{name:/^橡皮擦(?:\s|$)/}).click()
  await fluorine.click()
  await expect(fluorine).toHaveCount(0)
  await undo.click()
  await expect(fluorine).toBeVisible()
  await editor.getByRole('button',{name:/^清空画布(?:\s|$)/}).click()
  await expect(canvas.getByTestId('bond')).toHaveCount(0)
  await undo.click()
  await expect(fluorine).toBeVisible()
  await redo.click()
  await expect(canvas.getByTestId('bond')).toHaveCount(0)
  await undo.click()
  await expect(fluorine).toBeVisible()
  await expect(undo).toBeDisabled()
  // Verify all remaining toolbar buttons work and stay error-free: bond dropdown, rings, atoms, layout, H, R-group
  const pageErrors = []
  page.on('pageerror', err => pageErrors.push(err.message))
  await editor.getByRole('button',{name:/^平移画布/}).click()
  await expect(editor.locator('.drawing-tool-hint')).toContainText('平移画布')
  await editor.getByRole('button',{name:/^框选/}).click()
  await editor.getByRole('button',{name:/^单键(?:\s|$)/}).click()
  await editor.getByRole('button',{name:/^碳链工具/}).click()
  await editor.getByRole('button',{name:/^正电荷/}).click()
  await editor.getByRole('button',{name:/^负电荷/}).click()
  await editor.getByRole('button',{name:/^标记 R 位/}).click()
  await editor.getByRole('button',{name:/^苯环/}).click()
  await editor.getByRole('button',{name:/^环己烷/}).click()
  await editor.getByRole('button',{name:/^整理结构/}).click()
  await editor.getByRole('button',{name:/^显示\/隐藏显式氢/}).click()
  await undo.click()
  await editor.getByTestId('N-button').hover()
  await expect(editor.locator('.drawing-tool-hint')).toContainText('氮原子 N')
  await editor.getByRole('button',{name:/^元素周期表/}).click()
  await expect(page.getByText('Periodic table',{exact:false}).first()).toBeVisible()
  await page.getByTestId('close-window-button').filter({visible:true}).click()
  await editor.getByRole('button',{name:/^结构模板库/}).click()
  await page.getByTestId('close-window-button').filter({visible:true}).click()
  expect(pageErrors).toEqual([])
  await editor.getByRole('button',{name:'取消',exact:true}).click()
  await expect(coverageCount(page)).toHaveText('1 / 1')
})

test('载入相连的 R 位、逐编号设置取值并导出 Word', async ({page}, testInfo) => {
  const name = '合成案例 · 编辑新增 R 位'
  const project = await openProject(page, name)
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
  await openSystemPaper(page)

  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('2 / 2')
  const edit = draft.getByRole('button',{name:'编辑结构 式（I-1）',exact:true})
  const editor = page.getByRole('dialog',{name:'编辑结构 · 式（I-1）',exact:true})
  const input = editor.getByLabel('结构 SMILES')
  const load = editor.getByRole('button',{name:'载入画布',exact:true})
  const canvas = editor.getByTestId('canvas')
  const save = editor.getByRole('button',{name:'保存并重新核算',exact:true})

  for (const smiles of ['CC([R3])[R6]', 'CC[*:3][*:6]']) {
    await edit.click()
    await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
    await input.fill(smiles)
    await load.click()
    await expect(canvas.getByText('R3',{exact:true})).toBeVisible()
    await expect(canvas.getByText('R6',{exact:true})).toBeVisible()
    await save.click()
    if (smiles==='CC([R3])[R6]') {
      const impact = page.getByRole('dialog',{name:'核对母核变化'})
      await expect(impact).toContainText('2 条分子有多种拆分方式可还原原结构')
      await impact.getByText(/对照不同分配结果/).click()
      await expect(impact.getByText('另一种可还原的分配结果').first()).toBeVisible()
      await impact.getByRole('button',{name:'按画布保存待核对稿'}).click()
    } else {
      const impact = page.getByRole('dialog',{name:'核对母核变化'})
      await expect(impact).toContainText('拆分方式改变')
      await expect(impact).toContainText('还原一致 2 → 1 / 2')
      await impact.getByRole('button',{name:/按两段基团对应/}).click()
      await expect(impact).toContainText('还原一致 2 → 2 / 2')
      await impact.getByRole('button',{name:'按此拆分方式保存'}).click()
    }
    await expect(editor).toHaveCount(0)
    await expect(coverageCount(page)).toHaveText('2 / 2')
    await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
  }
  await edit.click()
  await expect(canvas.getByText('R3',{exact:true})).toBeVisible()
  await expect(canvas.getByText('R6',{exact:true})).toBeVisible()
  await editor.getByRole('button',{name:'取消',exact:true}).click()
  await draft.getByRole('button',{name:'调整取代基拆分位置',exact:true}).click()
  const rules=page.getByRole('dialog',{name:'设置相连变量拆分',exact:true})
  await rules.getByRole('tab',{name:'单独调整拆分方式',exact:true}).click()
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
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
  await expect(draft.locator('.draft-line.limit').filter({hasText:'在一些实施方案中，R3选自CH₂或O。'})).toHaveCount(1)
  await expect(draft.locator('.draft-line.limit').filter({hasText:'在一些实施方案中，R6选自甲基或乙基。'})).toHaveCount(1)
  await page.getByLabel('选择分子',{exact:true}).selectOption('B')
  const trace = page.locator('.structure-card details.input-assignment-trace')
  await trace.getByText('核对拆分与位置',{exact:true}).click()
  await expect(trace).toContainText('输入第 3 行 · 还原一致')
  await expect(trace).not.toContainText(/命中成文取值|正文里没找到|\[\*:/)
  await expect(trace.getByText(/^R3\s+O$/)).toBeVisible()
  await expect(trace.getByAltText('R3 的片段结构')).toHaveCount(0)
  await expect(page.locator('.formula-substituents')).toContainText('CH₂')
  await expect(draft.locator('button[data-text-fragment="O"]')).toHaveAttribute('title', '点击编辑 O')
  await expect(trace.getByText(/R6.*乙基/)).toBeVisible()
  await trace.getByRole('button',{name:'高亮原分子位置',exact:true}).first().click()
  await expect(trace.getByRole('img',{name:'原分子中的片段位置'})).toHaveAttribute('src',/highlight=/)
  await page.getByLabel('选择分子',{exact:true}).selectOption('A')
  const methylButton = draft.locator('button[data-text-fragment="甲基"]')
  await expect(methylButton).toHaveAttribute('title', '点击编辑 甲基')
  await methylButton.click()
  const textEditor = page.getByRole('dialog', {name:'编辑结构 · 甲基', exact:true})
  await expect(textEditor.getByTestId('canvas')).toBeVisible()
  await textEditor.getByRole('button', {name:'取消', exact:true}).click()
  await expect(textEditor).toHaveCount(0)
  const download=page.waitForEvent('download')
  await draft.getByRole('link',{name:/^导出.*Word$/}).click()
  await (await download).saveAs(testInfo.outputPath('linked-r-draft.docx'))
})

test('选择一次拆法即可批量填写并重新核算', async ({page}, testInfo) => {
  const name='合成案例 · 批量拆分相连 R 位'
  const project = await openProject(page, name)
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
  await openSystemPaper(page)
  const draft=page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'设置相连变量拆分',exact:true})
  await dialog.getByRole('tab',{name:'按相同片段拆分',exact:true}).click()
  await expect(dialog.getByLabel('选择拆法')).toContainText('匹配 2 条')
  await expect(dialog.getByText('1 条短片段以氢作为 R6 的取值。')).toBeVisible()
  await dialog.getByRole('button',{name:'按这个拆法批量填写',exact:true}).click()
  await expect(dialog.getByRole('status')).toContainText('已核对并填入 2 条')
  await dialog.screenshot({path:testInfo.outputPath('batch-split.png')})
  await dialog.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await confirmImpact(page,'还原一致 0 → 2 / 2')
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await expect(draft.locator('.draft-line.limit').filter({hasText:'R6选自H或甲基。'})).toHaveCount(1)
})

test('总通式显示元素变化与不存在的连接位并保存', async ({page}) => {
  const project = await openProject(page, '合成案例 · 总通式元素变化')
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
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  const primary = page.getByRole('article',{name:'单一通式',exact:true})
  await primary.getByRole('button',{name:'尝试生成单一通式',exact:true}).click()
  await expect(primary.getByRole('button',{name:'预览单一通式草稿',exact:true})).toBeVisible()
  await expect(primary.locator('details')).toHaveCount(0)
  await adoptScheme(page, primary, '单一通式')
  const draft = page.getByRole('region',{name:'基础权利要求草稿',exact:true})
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
  await editor.getByRole('button', {name:'对照编辑前的通式',exact:true}).click()
  await expect(editor.getByRole('img',{name:'编辑前的通式结构图'})).toBeVisible()
  await editor.getByRole('button', {name:'对照编辑前的通式',exact:true}).click()
  await editor.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await expect(editor.getByRole('alert')).toHaveText('修改前后是同一个结构。')
  await editor.getByRole('button',{name:'取消',exact:true}).click()
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(head)
  await page.getByLabel('选择分子',{exact:true}).selectOption('B')
  await expect(page.getByRole('heading',{name:'通式与变量',exact:true})).toBeVisible()
  await expect(page.getByRole('region',{name:'通式取代基'})).toHaveCount(0)
  const wordResponse = page.waitForResponse(/\/revisions\/[^/]+\/word\?system_only=true&chemdraw=true&image_fallback=true$/)
  const download = page.waitForEvent('download')
  await draft.getByRole('link',{name:/^导出.*Word$/}).click()
  expect((await download).suggestedFilename()).toMatch(/\.docx$/)
  expect((await wordResponse).headers()['x-markush-word-format']).toBe('chemdraw')
  await formula.click()
  await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  const smiles = editor.getByLabel('结构 SMILES')
  const original = await smiles.inputValue()
  expect(original).toContain('Cl')
  await smiles.fill(original.replace('Cl','F'))
  await editor.getByRole('button',{name:'载入画布',exact:true}).click()
  await expect(editor.getByRole('button',{name:'保存并重新核算',exact:true})).toBeEnabled()
  const canvas = editor.getByTestId('canvas')
  const sulfur = canvas.locator('[data-testid="atom"][data-atomLabel="S"]')
  await expect(sulfur).toHaveText('X1')
  await expect(canvas.getByText('S',{exact:true})).toHaveCount(0)
  await editor.getByRole('button',{name:'O',exact:true}).click()
  await sulfur.click({force:true})
  const oxygen = canvas.locator('[data-testid="atom"][data-atomLabel="O"]')
  await expect(oxygen).toHaveText('X1')
  await expect(canvas.getByTestId('atom').filter({hasText:/^O$/})).toHaveCount(0)
  await editor.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await page.getByRole('button',{name:'按画布保存待核对稿'}).click()
  await expect(editor).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('0 / 2')
})

test('单一通式与分组通式切换预览，导出和采用跟随当前方案', async ({ page }, testInfo) => {
  const project = await openProject(page, '合成案例 · 两套通式方案')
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
  await compareSavedSchemes(page)

  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:15000})
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  await page.getByRole('button',{name:'收起通式方案',exact:true}).click()
  await expect(page.getByRole('article',{name:'分组通式'})).toBeHidden()
  await page.getByRole('button',{name:'比较通式方案',exact:true}).click()
  const comparison = page.getByRole('region',{name:'基础通式方案'})
  const primary = comparison.getByRole('article',{name:'单一通式'})
  const grouped = comparison.getByRole('article',{name:'分组通式'})
  await expect(comparison.locator('.scheme-title')).toHaveText(['单一通式','分组通式'])
  await expect(primary.getByRole('button',{name:'尝试生成单一通式',exact:true})).toBeVisible()
  await expect(grouped.getByText('当前编辑',{exact:true})).toBeVisible()
  await expect(grouped).toContainText('2 套带变量通式')
  await expect(grouped).toContainText('还原一致 3 / 3')
  await expect(page.locator('.stats-grid .stat strong').first()).toHaveText('3')
  let limitedResultShown = false
  await page.route('**/total-formula', async route => {
    if (route.request().method()==='GET'&&!limitedResultShown) {
      limitedResultShown = true
      const {job_id}=await (await route.fetch()).json()
      await route.fulfill({status:200,json:{job_id,status:'search_limited',message:'合成验证：本次搜索达到时间上限。'}})
    } else await route.continue()
  })
  await primary.getByRole('button',{name:'尝试生成单一通式',exact:true}).click()
  await primary.getByRole('button',{name:'重新生成单一通式',exact:true}).click()
  await expect(primary.getByRole('button',{name:'预览单一通式草稿',exact:true})).toBeVisible({timeout:25000})
  await expect(comparison.locator('.scheme-option > details')).toHaveCount(0)
  const draft = page.getByRole('region',{name:'基础权利要求草稿'})
  const uniquePicture = primary.getByRole('button',{name:'查看结构原图 式（I-1）',exact:true})
  await expect.poll(()=>uniquePicture.locator('img').evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  // A slow first check must not leave the already saved structure blank on reopen.
  let releaseCheck
  const held=new Promise(resolve=>{releaseCheck=resolve})
  const slowRead=async route=>{
    if(route.request().method()==='GET') await held
    await route.continue()
  }
  await page.route('**/total-formula',slowRead)
  try {
    await page.reload({waitUntil:'domcontentloaded'})
    await openSystemPaper(page)
    await expect(uniquePicture).toBeVisible()
    await expect(primary.getByRole('button',{name:'预览单一通式草稿'})).toHaveCount(0)
    await expect(primary).not.toContainText(/正在读取|正在生成|正在试算|核验通过/)
    await expect(primary.locator('.total-progress')).toHaveCount(0)
  } finally {
    releaseCheck()
    await page.unroute('**/total-formula',slowRead)
  }
  await expect(primary.getByRole('button',{name:'预览单一通式草稿'})).toBeVisible()
  // Preview unique scheme card and explicitly adopt -> materializes independent unique formal draft.
  await adoptScheme(page, primary, '单一通式', {slowRefresh:true})
  await expect(primary).toContainText('当前编辑')
  await expect(draft.locator('.draft-document-head .version-meta')).toHaveCount(0)
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  await expect(draft.getByText('1. 一种式（I-1）所示的化合物。',{exact:true})).toBeVisible()
  await openAdvanced(page)
  await expect(page.getByRole('button',{name:'编辑通式与组合规则',exact:true})).toBeVisible()
  await openApproval(page)
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeEnabled()
  await compareSavedSchemes(page)
  const uniqueState = await (await page.request.get(root)).json()
  const uniqueHead = uniqueState.project.head_id
  expect(uniqueHead).not.toBe(original)

  // Switch back to grouped draft -> full independent draft preserved and editable.
  await adoptScheme(page, grouped, '分组通式')
  await expect(grouped).toContainText('当前编辑')
  const groupedDraft = page.getByRole('region',{name:'基础权利要求草稿'})
  await expect(groupedDraft.locator('.draft-formula')).toHaveCount(2)
  await expect(groupedDraft.getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',
    root+'/revisions/'+original+'/word?system_only=true&chemdraw=true&image_fallback=true')
  await openAdvanced(page)
  await expect(page.getByRole('button',{name:'编辑通式与组合规则',exact:true})).toBeVisible()
  await openApproval(page)
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeEnabled()
  await compareSavedSchemes(page)

  // Click unique thumbnail -> opens original formula modal read-only without switching scheme.
  await uniquePicture.click()
  const uniqueOriginal = page.getByRole('dialog',{name:'单一通式 式（I-1）原图',exact:true})
  await expect(uniqueOriginal.getByRole('img')).toBeVisible()
  await expect(uniqueOriginal.getByRole('button',{name:/编辑|保存/})).toHaveCount(0)
  await uniqueOriginal.getByRole('button',{name:'关闭',exact:true}).click()
  await adoptScheme(page, primary, '单一通式')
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
  await draft.getByRole('link',{name:/^导出.*Word$/}).click()
  expect((await download).suggestedFilename()).toMatch(/\.docx$/)

  // Confirm unique draft via normal review dialog and enter layering.
  await openApproval(page)
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  await page.getByRole('dialog').getByRole('button',{name:/确认/}).click()
  await expect(page.getByRole('heading',{name:'参考专利与本案依据',exact:true})).toBeVisible()
  await page.getByRole('navigation',{name:'项目工作台'}).getByRole('button',{name:'基础通式',exact:true}).click()
  await compareSavedSchemes(page)
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  await expect(primary).toContainText('当前编辑')
  await expect(draft.getByRole('heading',{name:'单一通式 · 基础权利要求草稿'})).toBeVisible()
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const after = await (await page.request.get(root)).json()
  expect(after.project.head_id).toBe(uniqueHead)
  const savedRevision = after.versions.find(row=>row.id===after.project.head_id)
  expect(savedRevision.parent_id).toBe(original)
  expect(savedRevision.reviewed_at).toBeTruthy()
  expect(after.versions.some(row=>row.id===original)).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  await expect(primary).toContainText('当前编辑')
  await expect.poll(()=>uniquePicture.locator('img').evaluate(img=>img.naturalWidth)).toBeGreaterThan(0)
  await expect(primary).toContainText('程序核验通过')
  await expect(primary).toContainText('还原一致 3 / 3')
  await expect(grouped).toContainText('还原一致 3 / 3')
  await expect(draft.getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',
    root+'/revisions/'+after.project.head_id+'/word?system_only=true&chemdraw=true&image_fallback=true')
  await expect(comparison).not.toContainText('尚未预览批量拆分结果总通式')
  const secondGroup = grouped.getByRole('button',{name:'查看结构原图 式（I-2）',exact:true})
  await secondGroup.click()
  const groupedOriginal = page.getByRole('dialog',{name:'分组通式 式（I-2）原图',exact:true})
  await expect(groupedOriginal.getByRole('img')).toBeVisible()
  await groupedOriginal.getByRole('button',{name:'关闭',exact:true}).click()
  await adoptScheme(page, grouped, '分组通式')
  await expect(grouped).toContainText('当前编辑')
  await expect(groupedDraft.locator('.draft-formula')).toHaveCount(2)
  await expect(groupedDraft.getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',
    root+'/revisions/'+original+'/word?system_only=true&chemdraw=true&image_fallback=true')
  await expect(page.getByText('更多操作',{exact:true})).toHaveCount(0)
  await adoptScheme(page, primary, '单一通式')
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(after.project.head_id)
  await expect(comparison.locator('.scheme-option').getByRole('button',{name:/^编辑/})).toHaveCount(0)
})

test('两个入口得到相同的单一通式时只显示一份草稿', async ({page}) => {
  const name = '合成案例 · 同一通式'
  const project = await openProject(page, name)
  const response = page.waitForResponse(r=>r.request().method()==='GET'&&r.url().endsWith('/total-formula')&&r.ok())
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  const result = await (await response).json()
  expect(result.equivalent).toBe(true)
  const draft = page.getByRole('region',{name:'基础权利要求草稿'})
  await expect(draft.locator('.draft-formula')).toHaveCount(1)
  const comparison = page.getByRole('region',{name:'基础通式方案'})
  await expect(comparison).toBeVisible()
  await expect(comparison.getByRole('heading',{name:'基础通式方案'})).toHaveText('单一通式')
  await expect(comparison.getByRole('button',{name:'查看结构原图 式（I-1）'})).toBeVisible()
  await expect(comparison.locator('img')).toHaveCount(0)
  await expect(draft.getByRole('link',{name:/^导出.*Word$/})).toHaveAttribute('href',
    new RegExp('/projects/'+project+'/revisions/[^/]+/word\\?system_only=true&chemdraw=true&image_fallback=true$'))
})

test('两个不同的单一通式可以切换查看', async ({page}) => {
  const name = '合成案例 · 两种单一通式'
  const project = await openProject(page, name)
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
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const total = await page.request.post(root+'/revisions/'+revision+'/total-formula',{headers})
  expect(total.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)

  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  const comparison = page.getByRole('region',{name:'基础通式方案'})
  const primary = comparison.getByRole('article',{name:'单一通式',exact:true})
  const grouped = comparison.getByRole('article',{name:'分组通式',exact:true})
  await expect(grouped).toContainText('当前编辑')
  await expect(primary.locator('.scheme-formulas li')).toHaveCount(1)
  await expect(grouped).toContainText('1 套带变量通式')
  await adoptScheme(page, primary, '单一通式')
  await expect(primary).toContainText('当前编辑')
  await expect(page.getByRole('region',{name:'基础权利要求草稿'}).locator('.draft-formula')).toHaveCount(1)
  await adoptScheme(page, grouped, '分组通式')
  await expect(grouped).toContainText('当前编辑')
  await expect(page.getByRole('region',{name:'基础权利要求草稿'}).locator('.draft-formula')).toHaveCount(1)
})

test('按编号重提桥连通式并保留未选结构', async ({ page }) => {
  await openProject(page, '合成案例 · 桥连系列')
  const bridge = await readFile(fixturePath('05_bridge_two_sites.csv'), 'utf8')
  await uploadCsv(page, {name:'bridge-and-control.csv', mimeType:'text/csv',
    buffer:Buffer.from(bridge.trimEnd()+'\nKEEP-01,CC(=O)O\n')})
  await expect(page.getByText('固定结构 4',{exact:true})).toBeVisible()
  const wordExport = page.getByRole('link',{name:/^导出.*Word$/})
  await expect(coverageStat(page)).toHaveAttribute('title','逐个分子还原一致')
  const initial = await wordExport.getAttribute('href')

  await openFullRules(page)
  const editor = page.getByRole('dialog', {name:'编辑基础 Markush规则',exact:true})
  await editor.getByText('为选中分子另设通式',{exact:true}).click()
  await editor.getByLabel('筛选分子编号').fill('B-')
  await expect(editor.getByRole('checkbox', {name:'KEEP-01',exact:true})).toHaveCount(0)
  for (const id of ['B-01','B-02','B-03']) await editor.getByRole('checkbox', {name:id,exact:true}).check()
  const core = editor.getByLabel('新分组骨架 SMILES')
  await core.fill('[*:1]c1ccccc1')
  await editor.getByRole('button', {name:'预览所选分子',exact:true}).click()
  await expect(editor.getByText('还原通过 0 / 3',{exact:true})).toBeVisible()
  await expect(editor.getByRole('button', {name:'采用新分组',exact:true})).toBeDisabled()
  await core.fill('[*:1]c1ccccc1[*:2]')
  await editor.getByRole('button',{name:'绘制新分组骨架',exact:true}).click()
  const sketch = page.getByRole('dialog',{name:'绘制新分组骨架',exact:true})
  await expect(sketch.getByRole('button',{name:'使用此结构'})).toBeEnabled({timeout:30000})
  await sketch.getByRole('button',{name:'使用此结构'}).click()
  await expect(sketch).toBeHidden()
  await editor.getByRole('button', {name:'预览所选分子',exact:true}).click()
  await expect(editor.getByText('还原通过 3 / 3',{exact:true})).toBeVisible()
  const preview = editor.getByRole('region', {name:'新分组通式预览'})
  await preview.getByText('系列 1 · 3 条',{exact:true}).click()
  await expect(preview.getByText('B-01',{exact:true})).toBeVisible()
  await expect(preview.getByText('KEEP-01',{exact:true})).toHaveCount(0)
  await editor.getByRole('button', {name:'采用新分组',exact:true}).click()
  await expect(editor.getByText('已纳入当前草稿。保存新版本后重算整批覆盖。')).toBeVisible()
  await expect(editor.getByRole('heading', {name:'带 R 位的通式 · 1 套'})).toBeVisible()
  await expect(editor.getByText('固定结构 · 1 个',{exact:true})).toBeVisible()
  await expect(editor.getByRole('button', {name:'新分组通式 1 · 3 条分配'})).toHaveAttribute('aria-pressed','true')
  await editor.getByRole('button', {name:'另存新版本并核验',exact:true}).click()
  await confirmImpact(page,'请确认归组')

  const stats = page.locator('.stat')
  await expect(wordExport).not.toHaveAttribute('href',initial)
  await expect(coverageStat(page)).toHaveAttribute('title','逐个分子还原一致')
  await expect(stats.filter({hasText:'通式'}).locator('strong')).toHaveText('1')
  await expect(page.getByText('固定结构 1',{exact:true})).toBeVisible()
  await expect(page.getByText('保留 4',{exact:true})).toBeVisible()
  const scope = page.locator('.draft-preview')
  await expect(scope.getByRole('heading',{name:/基础.*权利要求草稿/})).toBeVisible()
  await expect(scope.getByText(/适用通式|系列/)).toHaveCount(0)
  await scope.getByRole('button',{name:'式（I-1）',exact:true}).click()
  await expect(page.getByText('已列取值',{exact:true})).toBeVisible()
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
  await openApproval(page)
  await expect(page.getByRole('button',{name:'带差异确认',exact:true})).toBeEnabled()
  await openSystemPaper(page)

  const editor = page.getByRole('dialog',{name:'编辑基础 Markush规则',exact:true})
  await openFullRules(page)
  await editor.getByLabel('核算口径').selectOption('open')
  await editor.getByRole('button',{name:'另存新版本并核验'}).click()
  const impact = page.getByRole('dialog',{name:'核对保存影响'})
  await impact.getByRole('button',{name:'返回编辑'}).click()
  await expect(editor.getByLabel('核算口径')).toHaveValue('open')
  await editor.getByRole('button',{name:'另存新版本并核验'}).click()
  await confirmImpact(page,'只能部分核算')

  await openApproval(page)
  const recheck = page.getByRole('button',{name:'按已列组合重算',exact:true})
  await expect(recheck).toBeEnabled()
  await expect(confirm).toHaveCount(0)
  await recheck.click()
  await expect(editor.getByLabel('核算口径')).toHaveValue('finite')
  await editor.getByLabel('将允许组合作为取代基组合限制写入正文').check()
  await editor.getByRole('button',{name:'另存新版本并核验'}).click()
  await openApproval(page)
  await expect(confirm).toBeEnabled()

  await confirm.click()
  await expect(page.getByRole('dialog',{name:'记录人工复核'})).toBeVisible()
})

test('未开放分层时保留立体信息，主动建稿后核算、确认和导出', async ({ page }) => {
  await page.route(/\/api\/projects\/[^/]+(?:\/workspace)?$/, async route => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    await route.fulfill({response,json:{...await response.json(),layering_enabled:false}})
  })
  await openProject(page, '合成案例 · 立体信息核算')
  const nav = page.getByRole('navigation',{name:'项目工作台'})
  for(const name of ['分层撰写','现有技术对照']){
    await nav.getByRole('button',{name,exact:true}).click()
    await expect(page.getByRole('status')).toContainText(name==='分层撰写'?'当前账号未开放':'请先保存基础稿')
    await expect(page.getByRole('button',{name:'准备分层范围草稿'})).toHaveCount(0)
    await expect(page.locator('.layer-workspace')).toHaveCount(0)
  }
  await expect(page.locator('.stage-track')).toHaveCount(0)
  await importDraft(page, {name:'stereo-as-provided.csv', mimeType:'text/csv',
    buffer:Buffer.from('id,SMILES\nV-01,COc1ccncc1\nV-02,CC(F)O\n')})
  await openApproval(page)
  await expect(page.getByText('固定结构 2',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'按 CSV 原样核算',exact:true})).toHaveCount(0)
  await expect(page.getByRole('dialog',{name:'确认按 CSV 原样核算'})).toHaveCount(0)
  const stereo = page.getByRole('button',{name:'1 条未标手性/顺反',exact:true})
  await expect(stereo).toHaveAttribute('title',/按原样纳入/)
  await stereo.click()
  await expect(page.getByLabel('选择分子',{exact:true})).toHaveValue('V-02')
  await expect(page.getByText('未标手性/顺反',{exact:true})).toBeVisible()
  await expect(coverageStat(page)).toHaveAttribute('title','逐个分子还原一致')
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  const review = page.getByRole('dialog',{name:'记录人工复核'})
  await expect(review.getByText('本版有 1 个分子未标明手性/顺反构型，已按原样纳入，请核对后确认。')).toBeVisible()
  await review.getByRole('button',{name:'确认版本',exact:true}).click()
  await expect(page.getByText('本人已确认',{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'进入分层撰写',exact:true})).toBeDisabled()
  await expect(page.getByText('当前账号未开放案例分层。',{exact:true})).toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('link',{name:/^导出.*Word$/}).click()
  expect((await download).suggestedFilename()).toMatch(/\.docx$/)
  await page.getByRole('button',{name:'版本记录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'项目版本',exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'审核意见',exact:true})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'审核意见库',exact:true})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'后台任务',exact:true})).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'项目操作记录',exact:true})).toHaveCount(0)
  const entry=page.locator('.list-link').filter({hasText:'已确认'})
  await expect(entry).toHaveCount(1)
  await entry.click()
  await expect(coverageCount(page)).toHaveText('2 / 2')
})

test('生成进度区分排队、实际阶段、预计时间及超时后继续处理', async ({ page }, testInfo) => {
  await openProject(page, '合成案例 · 生成进度')
  let phase = 'queued'
  await page.route('**/jobs/*', async route => {
    const response = await route.fetch()
    const job = await response.json()
    if (!phase || job.kind!=='scaffolds') return route.fulfill({response})
    // Vary the job clock only. Release the real result for adoption afterwards.
    await route.fulfill({response,json:{...job,result:null,
      status:phase==='queued'?'queued':'running', progress:'核对桥接片段',
      timing:phase==='queued'?null:{started_at:Date.now()/1000-(phase==='overdue'?25:3),
        completed:6,total:12,estimate_seconds:[5,15],estimate_samples:2}}})
  })
  await page.getByLabel('导入清单').setInputFiles(fixturePath('01_correlated_sites.csv'))
  await page.getByRole('button',{name:'全自动生成',exact:true}).click()
  await page.getByRole('radio',{name:'系列分组',exact:true}).check()
  await page.getByRole('button',{name:'生成候选通式'}).click()
  const card = page.getByRole('region',{name:'候选通式计算进度'})
  const bar = card.getByRole('progressbar',{name:'通式生成进度'})
  await expect(card.getByText('等待前面的任务完成后开始处理')).toBeVisible()
  await expect(bar).not.toHaveAttribute('value')
  phase = 'running'
  await expect(card.getByText('核对桥接片段',{exact:true})).toBeVisible()
  await expect(bar).toHaveAttribute('value','6')
  await expect(card.getByText(/个阶段，各阶段耗时不同/)).toHaveCount(0)
  await expect(card.getByText(/预计约 5 秒–15 秒/)).toBeVisible()
  await page.screenshot({path:testInfo.outputPath('generation-progress.png'),fullPage:true})
  phase = 'overdue'
  await expect(card.getByText('已超过参考耗时，仍在处理上述阶段，完成后会自动显示结果。')).toBeVisible()
  phase = null
  await page.getByRole('button',{name:'核对整套分组'}).click()
  await page.getByRole('button',{name:'创建基础稿'}).click()
  await expect(page.getByRole('table',{name:'取代基结构矩阵'})).toBeVisible()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  await expect(card).toHaveCount(0)
})

test('结构编辑弹窗支持拖动、缩放、最大化，且支持从历史版本一键恢复', async ({ page }, testInfo) => {
  await enableMockModelUI(page)
  // Expose the image tab in this browser only. No image or recognition request is sent.
  await page.route('**/api/login',async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),local_only:false}})
  })
  await openProject(page, '合成案例 · 恢复与弹窗调整')
  await uploadCsv(page, fixturePath('01_correlated_sites.csv'))
  const wordExport = page.getByRole('link',{name:/^导出.*Word$/})
  await expect(coverageStat(page)).toHaveAttribute('title','逐个分子还原一致')
  const initialWordUrl = await wordExport.getAttribute('href')
  const initialId = initialWordUrl.match(/\/revisions\/([^/]+)\/word/)[1]

  // Open structure editor and verify drag-move, border-resize, and maximize/restore.
  await page.getByRole('button', {name:/^编辑结构 /}).first().click()
  const sketch = page.getByRole('dialog', {name:/编辑结构/})
  await expect(sketch.getByRole('button', {name:'保存并重新核算'})).toBeEnabled({timeout:30000})

  const drag = async (handle, dx, dy) => {
    const {x, y, width, height} = await handle.boundingBox()
    const startX = x + width / 2
    const startY = y + height / 2
    await page.mouse.move(startX, startY)
    await page.mouse.down()
    await page.mouse.move(startX + dx, startY + dy, {steps:4})
    await page.mouse.up()
  }
  const header = sketch.locator('header h2')
  const se = sketch.locator('.modal-resize-se')
  await drag(se, -80, -110)
  const beforeMove = await sketch.boundingBox()
  await drag(header, 50, 40)
  const afterMove = await sketch.boundingBox()
  expect(afterMove.x).toBeGreaterThan(beforeMove.x + 20)
  expect(afterMove.y).toBeGreaterThan(beforeMove.y + 15)

  await drag(se, 60, 40)
  const afterResize = await sketch.boundingBox()
  expect(afterResize.width).toBeGreaterThan(afterMove.width + 20)
  expect(afterResize.height).toBeGreaterThan(afterMove.height + 15)

  // Moving to either edge keeps the resize handle onscreen. Pulling outward at
  // the boundary must not shrink the dialog as it did when its footer overflowed.
  await drag(header, 320, 250)
  const atEdge = await sketch.boundingBox()
  const viewport = page.viewportSize()
  expect(atEdge.x + atEdge.width).toBeCloseTo(viewport.width - 8, 0)
  expect(atEdge.y + atEdge.height).toBeCloseTo(viewport.height - 8, 0)
  await drag(se, 12, 12)
  const afterEdgeResize = await sketch.boundingBox()
  expect(afterEdgeResize.width).toBeCloseTo(atEdge.width, 0)
  expect(afterEdgeResize.height).toBeCloseTo(atEdge.height, 0)

  await sketch.getByRole('button', {name:'最大化窗口'}).click()
  const maximized = await sketch.boundingBox()
  expect(maximized.width).toBeGreaterThan(afterResize.width)
  await sketch.getByRole('button', {name:'还原窗口'}).click()

  // Changing tools in the side panel must keep the canvas usable and the page in place.
  expect(await page.evaluate(() => document.body.style.overflow)).toBe('hidden')
  const shell = sketch.locator('.ketcher-shell')
  const shellBeforeExpand = await shell.boundingBox()
  await sketch.getByRole('button', {name:'从图片识别通式',exact:true}).click()
  await expect(sketch.getByLabel('通式图片',{exact:true})).toBeVisible()
  await sketch.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  await expect(sketch.getByLabel('通式图片',{exact:true})).toBeHidden()
  await expect(sketch.getByLabel('结构 SMILES',{exact:true})).toBeVisible()
  await sketch.getByRole('button', {name:'对照编辑前的通式',exact:true}).click()
  await expect(sketch.getByLabel('结构 SMILES',{exact:true})).toBeHidden()
  await expect(sketch.getByRole('img',{name:'编辑前的通式结构图'})).toBeVisible()
  const shellAfterExpand = await shell.boundingBox()
  expect(shellAfterExpand.height).toBeGreaterThanOrEqual(440)
  expect(shellAfterExpand.height).toBeGreaterThanOrEqual(Math.min(shellBeforeExpand.height, 460) - 2)
  await shell.scrollIntoViewIfNeeded()
  const shellBox = await shell.boundingBox()
  const scrollBefore = await sketch.evaluate(el => ({ modalTop: el.scrollTop, pageY: window.scrollY }))
  await page.mouse.move(shellBox.x + shellBox.width / 2, shellBox.y + shellBox.height / 2)
  await page.mouse.wheel(0, 240)
  const scrollAfter = await sketch.evaluate(el => ({ modalTop: el.scrollTop, pageY: window.scrollY }))
  expect(scrollAfter.modalTop).toBe(scrollBefore.modalTop)
  expect(scrollAfter.pageY).toBe(scrollBefore.pageY)
  await sketch.getByRole('button',{name:'最大化窗口'}).click()
  await sketch.getByRole('button',{name:'适应画布',exact:true}).click()
  await expect(sketch.getByTestId('zoom-selector').filter({visible:true})).toContainText('150%')
  await sketch.screenshot({path:testInfo.outputPath('molecule-editor.png')})
  await sketch.getByRole('button',{name:'还原窗口'}).click()

  await page.setViewportSize({width: 920, height: 700})
  await expect.poll(async () => {
    const {x, y, width, height} = await sketch.boundingBox()
    return x + width <= 912.5 && y + height <= 692.5
  }).toBe(true)
  await page.setViewportSize(viewport)
  await sketch.getByRole('button', {name:'取消'}).click()
  await expect(sketch).toBeHidden()
  expect(await page.evaluate(() => document.body.style.overflow)).toBe('')

  // Create a second version by switching scope to open, then restore the first version.
  await openFullRules(page)
  const editor = page.getByRole('dialog', {name:'编辑基础 Markush规则', exact:true})
  await editor.getByLabel('核算口径').selectOption('open')
  await editor.getByRole('button', {name:'另存新版本并核验'}).click()
  let resumeRead,startedRead
  const held=new Promise(resolve=>{resumeRead=resolve})
  const reading=new Promise(resolve=>{startedRead=resolve})
  await page.route('**/workspace',async route=>{
    startedRead()
    await held
    await route.continue()
  },{times:1})
  try {
    await confirmImpact(page,'只能部分核算')
    await reading
    await expect(editor).toBeVisible()
    await expect(editor.locator('form .modal-footer button.primary').filter({hasText:'保存中'})).toBeDisabled()
  } finally {resumeRead()}
  await expect(editor).toBeHidden()
  await openApproval(page)
  await expect(wordExport).not.toHaveAttribute('href',initialWordUrl)
  await expect(page.getByRole('button', {name:'按已列组合重算', exact:true})).toBeVisible()

  await page.getByRole('button', {name:'版本记录', exact:true}).click()
  const firstEntry = page.locator('[data-version="'+initialId+'"]')
  await expect(firstEntry).toHaveCount(1)
  await firstEntry.click()
  await expect(page.getByText('历史稿 · 只读')).toBeVisible()
  await page.getByRole('button', {name:'按此版恢复为新版本', exact:true}).click()
  const confirmDialog = page.getByRole('dialog', {name:'恢复历史版本', exact:true})
  const restored=page.waitForResponse(r=>r.url().includes('/restore?')&&r.request().method()==='POST')
  await confirmDialog.getByRole('button', {name:'确认恢复', exact:true}).click()
  const receipt=await restored
  expect(receipt.ok()).toBeTruthy()
  const {revision_id}=await receipt.json()
  expect(revision_id).not.toBe(initialId)
  await expect(page.getByRole('table',{name:'取代基结构矩阵'})).toBeVisible()
  await openApproval(page)
  await expect(wordExport).toHaveAttribute('href',new RegExp(revision_id+'/word'))
  await expect(coverageStat(page)).toHaveAttribute('title','逐个分子还原一致')
  await expect(page.getByRole('button', {name:'带差异确认', exact:true})).toBeEnabled()
})

test('正文片段可拆分为多个子 R 位，预览匹配并生成专利层级草稿与 Word', async ({ page }, testInfo) => {
  const name = '合成案例 · 片段拆分子 R 位'
  const project = await openProject(page, name)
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
  await openSystemPaper(page)

  const draft = page.getByRole('region', {name: /基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('6 / 6', {timeout:15000})

  // Open the first aromatic fragment and switch to split mode
  await draft.locator('.draft-line button[data-fragment="片段 A1"]').click()
  const editor = page.getByRole('dialog', {name: '编辑结构 · 片段 A1', exact:true})
  await expect(editor.getByRole('button', {name: '保存并重新核算'})).toBeEnabled({timeout:30000})
  await editor.getByRole('tab', {name: '进一步拆分取代基', exact:true}).click()
  await expect(editor.getByRole('button', {name: '预览拆分效果', exact:true})).toBeEnabled()

  // Load a 2-sub-R template via the SMILES helper (R2 = wavy mother attachment, R1 & R3 = new sub-R sites)
  await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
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
  await confirmImpact(page,/额外结构.*共发现 [1-9]/)
  await expect(editor).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('6 / 6', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
  await expect(draft.locator('.draft-line').filter({hasText: /在一些实施方案中，R2a选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line').filter({hasText: /在一些实施方案中，R2b选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line').filter({hasText: /上述含R2a和R2b的R2基团具体选自/})).toHaveCount(1)
  await expect(draft.getByLabel('已拆分的子 R 位')).toContainText('R2 → R2a、R2b（覆盖 5 种片段）')
  await draft.screenshot({path: testInfo.outputPath('fragment-split-draft.png')})

  const download = page.waitForEvent('download')
  await draft.getByRole('link', {name: /^导出.*Word$/}).click()
  await (await download).saveAs(testInfo.outputPath('fragment-split.docx'))

  // Derived drawings open the canvas directly. Editing the template changes
  // the referenced fragments, which are checked against the original CSV.
  const derivedEditor = page.getByRole('dialog', {name:/^编辑结构 · /})
  await draft.getByRole('button', {name:'乙氧基',exact:true}).click()
  await expect(derivedEditor.getByTestId('canvas')).toBeVisible()
  await expect(derivedEditor.getByText('波浪线端接回 R2 的子位点骨架。',{exact:true})).toBeVisible()
  await derivedEditor.getByRole('button', {name:'取消',exact:true}).click()
  await draft.getByRole('button', {name:'编辑R2 子位点骨架结构式',exact:true}).click()
  await expect(derivedEditor.getByTestId('canvas').getByText('R2a',{exact:true})).toBeVisible()
  await derivedEditor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  await derivedEditor.getByLabel('结构 SMILES').fill('[*:1]c1cnc([*:2])c([*:3])c1')
  await derivedEditor.getByRole('button', {name:'载入画布',exact:true}).click()
  const replaced = page.waitForResponse(response=>response.url().endsWith('/fragment')&&response.request().method()==='POST')
  await derivedEditor.getByRole('button', {name:'保存并重新核算',exact:true}).click()
  expect((await replaced).status()).toBe(409)
  await confirmImpact(page,'还原一致 6 → 1 / 6')
  await expect(coverageCount(page)).toHaveText('1 / 6', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)

  // Removing the split keeps the edited complete draft fragments.
  await draft.getByRole('button', {name: '撤销 R2 的 R2a、R2b 拆分', exact:true}).click()
  await confirmImpact(page,'子变量拆分定义减少')
  await expect(page.getByText('已撤销该子 R 位拆分并生成新版本。')).toBeVisible({timeout:15000})
  await expect(draft.getByLabel('已拆分的子 R 位')).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('1 / 6')
})

test('子 R 位取值可继续嵌套拆分并在成文中追溯', async ({page}) => {
  const name = '合成案例 · 子位点嵌套'
  const project = await openProject(page,name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'nested.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,FCCOc1ccc(-c2ccccc2)cc1\nB,ClCCOc1ccc(-c2ccccc2)cc1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const fragment = '[*:2]c1ccc(OCCF)cc1'
  const initial = await page.request.post(root+'/revisions',{headers,data:{
    batch_id,stage:1,title:name,write_combination_limits:true,groups:[{name:'series',core:'c1ccccc1[*:2]',
      assignments:{A:[fragment],B:['[*:2]c1ccc(OCCCl)cc1']}}],
  }})
  expect(initial.ok()).toBe(true)
  const {revision_id} = await initial.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('2 / 2')
  const first = await page.request.post(root+'/revisions/'+revision_id+'/fragment-split',{headers,data:{
    group:'series',original:fragment,template:'[*:2]c1ccc([*:3])cc1',format:'smiles',
  }})
  expect(first.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(draft.getByLabel('已拆分的子 R 位')).toContainText('R2 → R2a')
  await draft.getByRole('button',{name:'编辑R2a 的取值结构式',exact:true}).first().click()
  const editor = page.getByRole('dialog',{name:/编辑结构/})
  await editor.getByRole('tab',{name:'继续拆分取代基',exact:true}).click()
  await editor.getByRole('button',{name:'通过 SMILES 载入结构',exact:true}).click()
  await editor.getByLabel('结构 SMILES').fill('[*:2]OC[*:3]')
  await editor.getByRole('button',{name:'载入画布',exact:true}).click()
  await editor.getByRole('button',{name:'预览拆分效果',exact:true}).click()
  await expect(editor.getByRole('region',{name:'子 R 位拆分预览'})).toContainText('2 / 2 种 R2a 片段（覆盖 2 个分子）')
  await editor.getByRole('button',{name:'保存拆分方案',exact:true}).click()
  await expect(editor).toHaveCount(0)
  await expect(draft.getByLabel('已拆分的子 R 位')).toContainText('R2a → R2b')
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText('系统正文覆盖编号 2 / 2',{exact:true})).toBeVisible()
  const trace = page.locator('.input-assignment-trace')
  await trace.getByText('核对拆分与位置',{exact:true}).click()
  await trace.getByText('查看子变量取值',{exact:true}).click()
  await expect(trace).toContainText('R2b')
})

test('左侧抽屉清晰展示多个项目并支持搜索切换，且新分组通式兼容多种 Markush SMILES', async ({ page }) => {
  const prefix = '侧栏搜索 ' + randomUUID().slice(0, 8)
  const target = prefix + ' A · 历史项目'
  await openProject(page, target)
  await importDraft(page, {name: 'smiles-compat.csv', mimeType: 'text/csv',
    buffer: Buffer.from('id,SMILES\nM1,Fc1nccc(C)c1\nM2,Clc1nccc(CC)c1\n')})
  await expect(coverageCount(page)).toHaveText('2 / 2', {timeout:15000})
  const picker=page.getByRole('button',{name:'切换项目',exact:true})
  await picker.click()
  const list = page.locator('.pj-drawer .pj-directory')
  await expect(list.getByRole('button').filter({hasText:prefix})).toHaveCount(1)
  await page.keyboard.press('Escape')
  for (const letter of ['B', 'C', 'D']) {
    const title = prefix + ' ' + letter
    await openNewProject(page)
    const createDialog = page.getByRole('dialog', {name: '新建项目'})
    await createDialog.getByLabel('项目名称').fill(title)
    await createDialog.getByRole('button', {name: '创建项目', exact:true}).click()
    await expect(page.getByRole('heading', {name: title, exact:true})).toBeVisible()
  }

  // Reopen the drawer after a reload and locate an older project by name.
  const reloaded = page.waitForResponse(r=>r.request().method()==='GET' && r.url().endsWith('/api/projects'))
  await page.reload()
  const projects = await (await reloaded).json()
  expect(projects.filter(p=>p.name.startsWith(prefix))).toHaveLength(4)
  await picker.click()
  await expect(page.getByLabel(`共 ${projects.length} 个项目`)).toBeVisible()
  const search = page.getByLabel('搜索项目', {exact:true})
  await expect(search).toBeVisible()
  await search.fill(prefix + ' A')
  await expect(list.getByRole('button')).toHaveCount(1)
  await list.getByRole('button').filter({hasText:target}).click()
  await expect(page.getByRole('heading', {name: target, exact:true})).toBeVisible()
  await expect(list).toBeHidden()
  await picker.click()
  await expect(search).toHaveValue('')
  await expect(list.getByRole('button')).toHaveCount(projects.length)

  await page.reload()
  await picker.click()
  await expect(list.getByRole('button').filter({hasText:target})).toHaveAttribute('aria-pressed','true')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('heading',{name:target,exact:true})).toBeVisible()
  await expect(coverageCount(page)).toHaveText('2 / 2', {timeout:15000})
  await openAdvanced(page)
  await expect(page.getByRole('button', {name:'编辑通式与组合规则', exact:true})).toBeVisible()
  await openFullRules(page)
  const editor = page.getByRole('dialog', {name: '编辑基础 Markush规则', exact:true})
  await editor.getByText('为选中分子另设通式', {exact:true}).click()
  await editor.getByRole('checkbox', {name: 'M1', exact:true}).check()
  await editor.getByRole('checkbox', {name: 'M2', exact:true}).check()
  await editor.getByLabel('新分组骨架 SMILES').fill('R1c1nccc(c1)R2')
  await editor.getByRole('button', {name: '预览所选分子', exact:true}).click()
  await expect(editor.getByText('还原通过 2 / 2', {exact:true})).toBeVisible({timeout:15000})
  await editor.getByRole('button', {name: '绘制新分组骨架', exact:true}).click()
  const canvasEditor = page.getByRole('dialog', {name: '绘制新分组骨架', exact:true})
  const useStructure = canvasEditor.getByRole('button', {name: '使用此结构', exact:true})
  await expect(useStructure).toBeEnabled({timeout:15000})
  await canvasEditor.getByTestId('canvas').getByText('R2', {exact:true}).click()
  await canvasEditor.getByRole('textbox', {name: '自定义变量名'}).fill('Y1')
  await canvasEditor.getByRole('button', {name: '应用到选中原子', exact:true}).click()
  await useStructure.click()
  await expect(editor.getByLabel('新分组骨架 SMILES')).toHaveValue(/Y1/)
  await editor.getByRole('button', {name: '预览所选分子', exact:true}).click()
  await expect(editor.getByText('还原通过 2 / 2', {exact:true})).toBeVisible({timeout:15000})
})

test('指定骨架画布回填和重开时保留自定义变量名', async ({page}) => {
  const id = await openProject(page, '指定骨架自定义变量')
  const imported = await page.request.post(`/api/projects/${id}/imports`, {
    headers:{'X-Markush-Request':'1'},
    multipart:{file:{name:'core-input.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nM1,CCF\nM2,CCCl\n')}},
  })
  expect(imported.ok()).toBe(true)
  await page.reload()
  await openScaffold(page)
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
  const draft = page.getByRole('region', {name: '基础权利要求草稿'})
  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:15000})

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
  await editor.getByText('常用标签',{exact:true}).click()
  await editor.locator('.custom-var-presets').getByRole('button', {name: 'R1a', exact:true}).click()
  await expect(editor.getByText('已将选中位置设为 R1a', {exact:true})).toBeVisible()
  await expect(canvas.getByText('R1a', {exact:true})).toBeVisible()

  await save.click()
  await expect(editor).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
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

  // Rename Y1 -> Z1 right away, reject duplicate R1a, and rename Z1 -> R5 (another R<n> label on existing port)
  const varBox2 = editor2.getByRole('textbox', {name: '自定义变量名', exact:true})
  const applyVar2 = editor2.getByRole('button', {name: '应用到选中原子', exact:true})
  await varBox2.fill('R1a')
  await applyVar2.click()
  await expect(editor2.getByRole('alert')).toContainText('已存在变量 R1a')
  await varBox2.fill('Z1')
  await applyVar2.click()
  await expect(canvas2.getByText('Z1', {exact:true})).toBeVisible()

  await editor2.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  await editor2.getByLabel('结构 SMILES').fill('C(#C[*:1])c1c([*:2])c2cnc([*:3][*:6])[cH:1]c2n([*:4])c1=[O:2] |$;;;;;;;;;;;R5;;;;;;$|')
  await editor2.getByRole('button', {name:'载入画布', exact:true}).click()
  await expect(canvas2.getByText('R5', {exact:true}).first()).toBeVisible()
  await expect(editor2.getByRole('alert')).toHaveCount(0)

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
  await editor2.getByRole('button', {name:'变量设置',exact:true}).click()
  await editor2.getByRole('textbox', {name: '自定义变量名', exact:true}).fill('R3b')
  await editor2.getByRole('button', {name: '应用到选中原子', exact:true}).click()
  await expect(canvas2.getByText('R3b', {exact:true})).toBeVisible()
})

test('画布选中两条斜线中间的碳原子可设为 C1-C6 可变碳链并自动核算', async ({page}, testInfo) => {
  await openProject(page, '合成案例 · 可变碳链 C1-C6')
  const csv = 'id,SMILES\nM1,Fc1ccc(Cc2ccccn2)cc1\nM2,Fc1ccc(CCc2ccccn2)cc1\nM3,Fc1ccc(CCCc2ccccn2)cc1\n'
  await uploadCsv(page, {name:'chain-length.csv', mimeType:'text/csv', buffer:Buffer.from(csv)})
  const draft = page.getByRole('region', {name:/基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:15000})

  await draft.getByRole('button', {name:'编辑结构 式（I-1）', exact:true}).click()
  const editor = page.getByRole('dialog', {name:'编辑结构 · 式（I-1）', exact:true})
  const save = editor.getByRole('button', {name:'保存并重新核算', exact:true})
  await expect(save).toBeEnabled({timeout:15000})

  // Load a single-carbon bridge between the two rings, then click the middle carbon atom and set C1-C6!
  await editor.getByRole('button', {name:'通过 SMILES 载入结构', exact:true}).click()
  await editor.getByLabel('结构 SMILES').fill('Fc1ccc(Cc2ccccn2)cc1')
  await editor.getByRole('button', {name:'载入画布', exact:true}).click()
  await expect(save).toBeEnabled({timeout:15000})

  // Select the middle aliphatic CH2 carbon (the only non-aromatic C atom with degree 2, located near the center)
  const canvas = editor.getByTestId('canvas')
  const middleCarbon = await canvas.evaluate(svg => {
    const atoms = [...svg.querySelectorAll('[data-testid="atom"]')]
    const carbons = atoms
      .filter(el => (el.getAttribute('data-atomlabel') || el.getAttribute('data-atomLabel') || '') === 'C')
      .map(el => {
        const r = el.getBoundingClientRect()
        return {x: r.x + r.width / 2, y: r.y + r.height / 2}
      })
    if (!carbons.length) throw new Error('No carbon atoms found on canvas')
    const xs = carbons.map(c => c.x).sort((a, b) => a - b)
    const midX = (xs[0] + xs[xs.length - 1]) / 2
    carbons.sort((a, b) => Math.abs(a.x - midX) - Math.abs(b.x - midX))
    return carbons[0]
  })
  await editor.getByRole('button', {name:'变量设置', exact:true}).click()
  await page.mouse.click(middleCarbon.x, middleCarbon.y)
  await editor.getByText('碳链长度（如 C1-C6）').click()
  await editor.getByRole('button', {name:'C1-C6', exact:true}).click()
  await expect(editor.getByRole('img', {name:'选区预览 C1-C6'})).toBeVisible()
  await editor.getByRole('button', {name:'设为 C1-C6', exact:true}).click()
  await expect(editor.getByText(/已载入选区方案/)).toBeVisible()
  await expect(canvas.getByText('C1-C6', {exact:true})).toBeVisible()
  await editor.screenshot({path:testInfo.outputPath('editor-chain-length.png')})

  await save.click()
  const decision = page.getByRole('dialog',{name:'核对母核变化'})
  await expect(decision).toContainText('拆分方式改变')
  await decision.getByRole('button',{name:'按画布保存待核对稿'}).click()
  await expect(editor).toHaveCount(0, {timeout:15000})
  await expect(coverageCount(page)).toHaveText('3 / 3', {timeout:15000})
  await expect(draft.locator('.draft-line').filter({hasText:/C1-C6/})).toHaveCount(1)
})

test('启用取代基组合限制后正文保留允许搭配并排除交叉组合', async ({page}) => {
  const name = '合成案例 · 变量取代基组合限制'
  const project = await openProject(page, name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'conditions.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,Fc1nccc(C)c1\nB,Clc1nccc(O)c1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const saved = await page.request.post(root+'/revisions',{headers,data:{
    batch_id,stage:1,title:name,groups:[{name:'series',core:'[*:1]c1nccc([*:2])c1',
      assignments:{A:['F[*:1]','C[*:2]'], B:['Cl[*:1]','O[*:2]']}}],
  }})
  expect(saved.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText(/系统正文覆盖编号 2 \/ 2 · 还覆盖 .* 个输入以外的结构/)).toBeVisible()
  const report=draft.locator('.integrity-report')
  await draft.getByRole('button',{name:/核验详情|核验待处理/}).click()
  await expect(draft.getByRole('region',{name:'核验详情'})).toContainText('权利要求覆盖范围 · 待核对')
  await draft.getByRole('button',{name:/取代基来源/}).click()
  await report.getByRole('searchbox',{name:'筛选变量取值'}).fill('Cl[*:1]')
  await expect(report.getByRole('button',{name:'B',exact:true})).toBeVisible()
  await expect(report.getByRole('button',{name:'A',exact:true})).toHaveCount(0)
  await draft.getByRole('button',{name:/取代基来源/}).click()
  await openApproval(page)
  await expect(page.getByRole('button',{name:'带差异确认',exact:true})).toBeEnabled()
  await openSystemPaper(page)
  await openFullRules(page)
  const dialog = page.getByRole('dialog').filter({has:page.getByLabel('将允许组合作为取代基组合限制写入正文')})
  const option = dialog.getByRole('checkbox',{name:'将允许组合作为取代基组合限制写入正文'})
  await expect(option).not.toBeChecked()
  await option.check()
  await dialog.getByRole('button',{name:'另存新版本并核验',exact:true}).click()
  await expect(dialog).toHaveCount(0)
  await expect(draft.getByText('本式各变量的取值须符合下列任一组限定。每组内各项同时满足。',{exact:true})).toBeVisible()
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText('系统正文覆盖编号 2 / 2',{exact:true})).toBeVisible()
  await expect(draft.getByText(/还覆盖 .* 个输入以外的结构/)).toHaveCount(0)
  await openApproval(page)
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeEnabled()
  await page.reload()
  await openSystemPaper(page)
  await expect(draft.getByText('本式各变量的取值须符合下列任一组限定。每组内各项同时满足。',{exact:true})).toBeVisible()
})

const connectedVariableCases = [
  {kind:'支链', core:'Oc1ccc([*:14]([*:22])[*:31])cc1', unique:'C(F)F', ambiguous:'C(F)Cl'},
  {kind:'闭环', core:'Oc1ccc([*:14]2[*:22][*:31]2)cc1', unique:'C2CC2', ambiguous:'C2CO2'},
]

for (const {kind,core,unique,ambiguous} of connectedVariableCases) {
  test(`${kind}变量自动填写唯一拆分方式并可确认有歧义的分组`, async ({page}) => {
    const name = `合成案例 · ${kind}按端点拆分`
    const project = await openProject(page,name)
    const root = '/api/projects/'+project
    const headers = {'X-Markush-Request':'1'}
    const values = {A:unique,B:ambiguous,C:ambiguous}
    const csv = 'id,SMILES\n'+Object.entries(values).map(([id,value])=>`${id},Oc1ccc(${value})cc1`).join('\n')
    const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
      name:'graph.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
    }}})
    expect(upload.ok()).toBe(true)
    const {batch_id} = await upload.json()
    const initial = await page.request.post(root+'/revisions',{headers,data:{
      batch_id,stage:1,title:name,write_combination_limits:true,groups:[{name:'series',core:'Oc1ccc([*:14])cc1',
        combinations:[[`[*:14]${unique}`],[`[*:14]${ambiguous}`]],
        assignments:Object.fromEntries(Object.entries(values).map(([id,value])=>[id,[`[*:14]${value}`]]))}],
    }})
    expect(initial.ok()).toBe(true)
    const {revision_id} = await initial.json()
    await page.reload()
    await openSystemPaper(page)
    await expect(coverageCount(page)).toHaveText('3 / 3')
    const edit = await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
      group:'series',replacement:core,
    }})
    expect(edit.ok()).toBe(true)
    await page.reload()
    await openSystemPaper(page)
    await expect(coverageCount(page)).toHaveText('1 / 3')
    const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
    await expect(draft.getByText('2 条有候选拆分方式',{exact:true})).toBeVisible()
    await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
    const dialog = page.getByRole('dialog',{name:'设置相连变量拆分'})
    await expect(dialog.getByRole('tab',{name:'按端点拆分',exact:true})).toHaveAttribute('aria-selected','true')
    await dialog.getByText('待确认 2 条（1 组）',{exact:true}).click()
    const save = dialog.getByRole('button',{name:'保存并重新核算',exact:true})
    await expect(save).toBeDisabled()
    await dialog.getByRole('button',{name:'对此组采用拆分方式 1',exact:true}).click()
    await expect(dialog.getByText('本组 2 / 2 条通过结构还原检查。',{exact:true})).toBeVisible()
    await save.click()
    await expect(dialog).toHaveCount(0)
    await expect(coverageCount(page)).toHaveText('3 / 3')
    await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
    await expect(draft.getByText('系统正文覆盖编号 3 / 3',{exact:true})).toBeVisible()
  })
}

test('串联中间变量可确认单键并追溯原分子的实际连接', async ({page}) => {
  const name = '合成案例 · 可省略的串联连接基'
  const project = await openProject(page, name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'optional.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nA,Oc1ccc(CF)cc1\nB,Oc1ccc(CF)cc1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const parts = ['R3=C([*:3])[*:1]', 'R8=F[*:1]']
  const saved = await page.request.post(root+'/revisions',{headers,data:{
    batch_id, stage:1, title:name, groups:[{name:'series',core:'Oc1ccc([*:3][*:8])cc1',
      assignments:{A:parts, B:parts}}],
  }})
  expect(saved.ok()).toBe(true)
  const {revision_id} = await saved.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('2 / 2')
  const changed = await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
    group:'series', replacement:'Oc1ccc([*:3][*:8][*:9])cc1',
  }})
  expect(changed.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('0 / 2')
  await page.route('**/linked-r-splits',async route=>{
    const body = route.request().postDataJSON()
    if (body.summary_only) return route.continue()
    if (!body.review_exceptions) {
      const response = await route.fetch()
      return route.fulfill({response,json:{...await response.json(),ai_available:true}})
    }
    const url = route.request().url()
    const data = {group:body.group,assignments:body.assignments}
    const candidates = await (await page.request.post(url,{headers,data})).json()
    const [pending] = candidates.pending_groups
    const [cut] = pending.optional_bond_cuts
    const verified = await (await page.request.post(url,{headers,data:{...data,review_cut:cut}})).json()
    return route.fulfill({json:{
      assignments:verified.assignments,remaining_groups:0,summary:'核对单键连接',
      recommendations:[{...pending,cut,kind:'single_bond',option:1}],
    }})
  })
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
  const dialog = page.getByRole('dialog',{name:'设置相连变量拆分'})
  await dialog.getByText('待确认 2 条（1 组）',{exact:true}).click()
  await expect(dialog.getByText('单键直连',{exact:true})).toBeVisible()
  await dialog.getByRole('button',{name:'推荐取代基拆分方案',exact:true}).click()
  const suggestion = dialog.getByText('单键直连建议',{exact:true})
  await expect(suggestion).toBeVisible()
  const save = dialog.getByRole('button',{name:'保存并重新核算',exact:true})
  await expect(save).toBeDisabled()
  await suggestion.click()
  await dialog.getByRole('button',{name:'应用此类 2 条',exact:true}).click()
  await expect(dialog.getByText('已填写 2 条通过还原的取值，保存后更新草稿。',{exact:true})).toBeVisible()
  await save.click()
  await expect(dialog).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText('系统正文覆盖编号 2 / 2',{exact:true})).toBeVisible()
  const trace = page.locator('.input-assignment-trace')
  await trace.getByText('核对拆分与位置',{exact:true}).click()
  await expect(trace).toContainText(/R8\s+单键/)
})

test('串联变量可预览并保存末端环取 H 的新拆分方式', async ({page}) => {
  const name = '合成案例 · 末端环新拆分方式'
  const project = await openProject(page,name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'terminal.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,Oc1ccc(OC2CCCCC2)cc1\nB,Oc1ccc(OC2CCCCC2)cc1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const initial = await page.request.post(root+'/revisions',{headers,data:{
    batch_id,stage:1,title:name,groups:[{name:'series',core:'Oc1ccc([*:3])cc1',
      assignments:{A:['[*:3]OC2CCCCC2'],B:['[*:3]OC2CCCCC2']}}],
  }})
  expect(initial.ok()).toBe(true)
  const {revision_id} = await initial.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('2 / 2')
  const edit = await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
    group:'series',replacement:'Oc1ccc([*:3][*:8][*:9])cc1',
  }})
  expect(edit.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('0 / 2')
  await page.route('**/linked-r-splits',async route=>{
    if (!route.request().postDataJSON().review_exceptions) {
      const response = await route.fetch()
      return route.fulfill({response,json:{...await response.json(),ai_available:true,terminal_rule_available:true}})
    }
    const cut = ['O([*:1])[*:3]','C1CC([*:2])CCC1[*:1]','[H][*:2]']
    const parts = cut.map((fragment,index)=>`${['R3','R8','R9'][index]}=${fragment}`)
    return route.fulfill({json:{assignments:{A:parts,B:parts},remaining_groups:0,
      recommendations:[{ids:['A','B'],sites:['R3','R8','R9'],original:'C1CCC(O[*:3])CC1',cut,
        kind:'terminal_ring_hydrogen',reason:'保留前序切分，末位在图示的环上连接位置取 H。'}]}})
  })
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
  const dialog = page.getByRole('dialog',{name:'设置相连变量拆分'})
  await dialog.getByRole('button',{name:'推荐取代基拆分方案',exact:true}).click()
  await dialog.getByText('末端环取 H 的新拆分方式',{exact:true}).click()
  await expect(dialog.getByText('氢（H）',{exact:true})).toBeVisible()
  const save = dialog.getByRole('button',{name:'保存并重新核算',exact:true})
  await expect(save).toBeDisabled()
  await dialog.getByRole('button',{name:'应用此类 2 条',exact:true}).click()
  await expect(dialog.getByText('已填写 2 条通过还原的取值，保存后更新草稿。',{exact:true})).toBeVisible()
  await save.click()
  await expect(coverageCount(page)).toHaveText('2 / 2')
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText('系统正文覆盖编号 2 / 2',{exact:true})).toBeVisible()
})

test('串联变量可预览并复用人工拆分方式到不同的同类片段', async ({page}) => {
  const name = '合成案例 · 复用人工拆分方式'
  const project = await openProject(page, name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'reuse.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nA,Oc1ccc(ONCC)cc1\nB,Oc1ccc(ONCCC)cc1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const saved = await page.request.post(root+'/revisions',{headers,data:{
    batch_id, stage:1, title:name, groups:[{name:'series',core:'Oc1ccc([*:3][*:5])cc1',
      assignments:{A:['R3=O([*:3])[*:1]','R5=CCN[*:1]'], B:['R3=O([*:3])[*:1]','R5=CCCN[*:1]']}}],
  }})
  expect(saved.ok()).toBe(true)
  const {revision_id} = await saved.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('2 / 2')
  const changed = await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
    group:'series', replacement:'Oc1ccc([*:3][*:5][*:6])cc1',
  }})
  expect(changed.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('0 / 2')
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
  const dialog = page.getByRole('dialog',{name:'设置相连变量拆分'})
  await dialog.getByText('待确认 2 条（2 组）',{exact:true}).click()
  const previews = dialog.getByRole('button',{name:'预览同类分子',exact:true})
  await expect(previews).toHaveCount(2)
  const apply = dialog.getByRole('button',{name:'对本组及同类应用',exact:true})
  await previews.first().click()
  const results = dialog.locator('[aria-label="同类分子复用预览"]')
  await expect(results).toBeVisible()
  if (!await apply.isVisible()) await previews.last().click()
  await expect(results).toContainText('本组外另有 1 条符合相同切口条件并通过还原。编号 B')
  await expect(dialog.getByRole('button',{name:'保存并重新核算',exact:true})).toBeDisabled()
  await apply.click()
  await expect(dialog.getByText('已填写 2 条通过还原的取值，保存后更新草稿。',{exact:true})).toBeVisible()
  await dialog.getByRole('button',{name:'保存并重新核算',exact:true}).click()
  await expect(coverageCount(page)).toHaveText('2 / 2')
})

for (const scenario of [
  {name:'合成案例 · 环上 H 复用 · 后端拒绝', structures:{A:'C2CCCC2',B:'C2CC(=O)CC2',C:'C2C(=O)CCC2'}, rejected:true},
  {name:'合成案例 · 环上 H 复用 · 修正成功', structures:{A:'C2CCNC2',B:'C2C(=O)CNC2',C:'C2CCOC2'}, rejected:false},
]) test(`串联环上 H 可从 AI 建议预览并批量修正：${scenario.rejected?'后端拒绝':'修正成功'}`, async ({page}) => {
  const name = scenario.name
  const project = await openProject(page,name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const structures = scenario.structures
  const csv = 'id,SMILES\n'+Object.entries(structures).map(([id,smiles])=>`${id},Oc1ccc(O${smiles})cc1`).join('\n')
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'ring.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const assignments = Object.fromEntries(Object.entries(structures)
    .map(([id,smiles])=>[id,['R3=O([*:3])[*:1]',`R8=[*:1]${smiles}`]]))
  const saved = await page.request.post(root+'/revisions',{headers,data:{
    batch_id,stage:1,title:name,groups:[{name:'series',core:'Oc1ccc([*:3][*:8])cc1',assignments}],
  }})
  expect(saved.ok()).toBe(true)
  const {revision_id} = await saved.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const edited = await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
    group:'series',replacement:'Oc1ccc([*:3][*:8][*:9])cc1',
  }})
  expect(edited.ok()).toBe(true)
  const {revision_id:editedRevisionId} = await edited.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('0 / 3')
  const includeStructuresRequests = []
  await page.route('**/linked-r-splits',async route=>{
    const body = route.request().postDataJSON()
    if (body.summary_only) return route.continue()
    if (!body.review_exceptions) {
      const response = await route.fetch()
      return route.fulfill({response,json:{...await response.json(),ai_available:true}})
    }
    const url = route.request().url()
    const data = {group:body.group,assignments:body.assignments}
    const candidates = await (await page.request.post(url,{headers,data})).json()
    const source = candidates.pending_groups.find(item=>item.ids[0]==='A')
    const cut = source.ring_hydrogen_cuts[1]
    const verified = await (await page.request.post(url,{headers,data:{
      ...data,assignments:{A:data.assignments.A},review_cut:cut,
    }})).json()
    includeStructuresRequests.push(Boolean(body.include_repair_structures))
    return route.fulfill({json:{
      assignments:verified.assignments,remaining_groups:2,summary:'核对对应的环上位置',
      recommendations:[{...source,cut,kind:'ring_hydrogen',option:2}],
      repair_preview:body.include_repair_structures
        ? {before:0,after:1,total:3,remaining:2,protected:0,selected:1,can_apply:true,reason:'',
          status:'needs_correction',extra_count:0,scope_complete:false}
        : {before:0,after:1,total:3,remaining:2,protected:0,selected:1,can_apply:false,
          reason:'测试建议未通过整批修正校验。',status:'needs_correction',extra_count:0,scope_complete:false},
    }})
  })
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
  const dialog = page.getByRole('dialog',{name:'设置相连变量拆分'})
  const includeStructures = dialog.getByLabel('向 WorkBuddy 提供通式和示例分子结构',{exact:true})
  await expect(includeStructures).not.toBeChecked()
  const generate = dialog.getByRole('button',{name:'推荐取代基拆分方案',exact:true})
  await generate.click()
  const advice = dialog.getByRole('region',{name:'相似片段归类'})
  const repairPreview = advice.getByRole('region',{name:'建议整批保存前检查'})
  await expect(repairPreview).toContainText('还原成功数：0 → 1 / 3')
  await expect(repairPreview).toContainText('待处理 2')
  await expect(repairPreview).toContainText('受保护 0')
  await expect(repairPreview).toContainText('已选 1')
  await advice.getByText('环上 H 位点建议',{exact:true}).click()
  await expect(repairPreview).toContainText('测试建议未通过整批修正校验。')
  await expect(advice.getByRole('button',{name:'应用此类 1 条',exact:true})).toBeDisabled()
  await expect(advice.getByRole('button',{name:'预览同类分子',exact:true})).toBeDisabled()
  await expect(includeStructures).not.toBeChecked()

  await includeStructures.check()
  await generate.click()
  await expect(includeStructures).not.toBeChecked()
  await expect(repairPreview).toContainText('还原成功数：0 → 1 / 3')
  await expect(repairPreview).not.toContainText('测试建议未通过整批修正校验。')
  await advice.getByText('环上 H 位点建议',{exact:true}).click()
  await expect(advice.getByRole('button',{name:'应用此类 1 条',exact:true})).toBeEnabled()
  await expect(repairPreview).toContainText('范围尚未算完')
  await expect(repairPreview).toContainText('需要修正')
  expect(includeStructuresRequests).toEqual([false,true])
  await advice.getByRole('button',{name:'预览同类分子',exact:true}).click()
  const preview = advice.getByRole('region',{name:'同类分子复用预览'})
  await expect(preview).toContainText('本组外另有 1 条符合相同切口条件并通过还原。编号 B')
  await expect(preview).toContainText('本次预览仍有 1 条待确认。')
  const save = dialog.getByRole('button',{name:'保存并重新核算',exact:true})
  await expect(save).toBeDisabled()
  await preview.getByRole('button',{name:'对本组及同类应用',exact:true}).click()
  await expect(dialog.getByText('已填写 2 条通过还原的取值，保存后更新草稿。',{exact:true})).toBeVisible()
  await expect(save).toBeEnabled()
  const repairSaved = page.waitForResponse(response=>response.url().endsWith('/linked-r-splits/save-repair')&&
    response.request().method()==='POST')
  await save.click()
  const repairResponse = await repairSaved
  const repairRequest = repairResponse.request()
  expect(repairRequest.postDataJSON()).toMatchObject({group:{name:'series'},repair_ids:['A','B']})
  if (scenario.rejected) {
    expect(repairResponse.status()).toBe(400)
    await expect(coverageCount(page)).toHaveText('0 / 3')
    await expect(dialog).toContainText('建议仍有变量分配或片段完整性问题')
    const current = await page.request.get(root,{headers})
    expect(current.ok()).toBe(true)
    const currentProject = await current.json()
    expect(currentProject.project.head_id).toBe(editedRevisionId)
  } else {
    await expect(coverageCount(page)).toHaveText('2 / 3')
    await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
    await expect(draft.getByText(/系统正文覆盖编号 2 \/ 3/)).toBeVisible()
  }
})

test('在画布保存三个串联变量并按组确认歧义', async ({page}, testInfo) => {
  await enableMockModelUI(page)
  const name = '三个串联变量'
  const id = await openProject(page, name)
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
  await openSystemPaper(page)
  const draft = page.getByRole('region', {name:'基础权利要求草稿'})
  await expect(coverageCount(page)).toHaveText('4 / 4', {timeout:15000})
  const edit = draft.getByRole('button', {name:'编辑结构 式（I-1）',exact:true})
  await edit.click()
  const editor = page.getByRole('dialog', {name:/编辑结构/})
  const save = editor.getByRole('button', {name:'保存并重新核算',exact:true})
  await expect(save).toBeEnabled({timeout:15000})
  const imagePath = '**/api/structure/image-to-formula?*'
  await page.route(imagePath, route=>route.fulfill({json:{
    smiles:'Oc1ccc([*:3][*:8][*:9])cc1', variables:['R3','R8','R9'], warnings:['核对 R9 的位置'],
  }}))
  await editor.getByRole('button', {name:'从图片识别通式',exact:true}).click()
  await editor.getByLabel('通式图片', {exact:true}).setInputFiles({
    name:'formula.png', mimeType:'image/png',
    buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aTYQAAAAASUVORK5CYII=', 'base64'),
  })
  await editor.getByRole('button', {name:'识别并载入画布',exact:true}).click()
  await expect(editor.getByText('核对 R9 的位置', {exact:true})).toBeVisible()
  await page.unroute(imagePath)
  await editor.getByRole('button',{name:'变量设置',exact:true}).click()
  const canvas = editor.getByTestId('canvas')
  for (const [site, label] of [['R8','R3a'],['R9','R3b']]) {
    await canvas.getByText(site, {exact:true}).first().click()
    await editor.getByRole('textbox', {name:'自定义变量名',exact:true}).fill(label)
    await editor.getByRole('button', {name:'应用到选中原子',exact:true}).click()
    await expect(canvas.getByText(label, {exact:true})).toBeVisible()
  }
  await save.click()
  await page.getByRole('button',{name:'按画布保存待核对稿'}).click()
  await expect(editor).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('1 / 4', {timeout:15000})
  const review = draft.getByRole('region', {name:'相连变量处理',exact:true})
  await expect(review.getByText('R3b 有 3 条待处理', {exact:true})).toBeVisible()
  await expect(review.getByText('3 条有候选拆分方式', {exact:true})).toBeVisible()
  const auditReason = draft.getByText('请定义 R3b 的取值和连接端点。（2 处）', {exact:true})
  await expect(auditReason).toBeHidden()
  await expect(draft.locator('.draft-paper')).not.toContainText('请定义')
  await review.screenshot({path:testInfo.outputPath('chain-review-card.png')})
  await draft.getByRole('button',{name:/核验详情 · 正文/}).click()
  await draft.getByText(/成文核对详情/).click()
  await expect(auditReason).toBeVisible()
  const splitPath = '**/linked-r-splits'
  await page.route(splitPath, async route => {
    const body = route.request().postDataJSON()
    if (!body.ai_classify) {
      const response = await route.fetch()
      return route.fulfill({response,json:{...(await response.json()),ai_available:true}})
    }
    // Simulate WorkBuddy combining different exact fragments into one review class.
    const url = route.request().url()
    const request = {group:body.group,assignments:body.assignments}
    const candidates = await (await page.request.post(url,{headers,data:request})).json()
    const assignments = {}
    const recommendations = []
    for (const proposed of candidates.pending_groups) {
      const selected = Object.fromEntries(proposed.ids.map(id=>[id,body.assignments[id]]))
      const preview = await (await page.request.post(url,{headers,data:{...request,assignments:selected,review_cut:proposed.cuts[0]}})).json()
      Object.assign(assignments,preview.assignments)
      recommendations.push({...proposed,cut:proposed.cuts[0],option:1})
    }
    return route.fulfill({json:{assignments,remaining_groups:0,recommendations,
      classes:[{label:'近端碳之后切分',reason:'保留靠近母核的一段。',ids:Object.keys(assignments),examples:recommendations}]}})
  })
  await review.getByRole('button', {name:'批量处理切分',exact:true}).click()
  const dialog = page.getByRole('dialog', {name:'设置相连变量拆分'})
  await dialog.getByText('待确认 3 条（2 组）', {exact:true}).click()
  await expect(dialog.getByRole('button', {name:'B、C · 2 种拆分方式',exact:true})).toHaveAttribute('aria-expanded','true')
  await expect(dialog.getByRole('button', {name:'D · 2 种拆分方式',exact:true})).toHaveAttribute('aria-expanded','false')
  await dialog.getByRole('button', {name:'推荐取代基拆分方案',exact:true}).click()
  await expect(dialog.getByText(/建议 3 条，归为 1 类/)).toBeVisible()
  await expect(dialog.getByText('归类建议拆分方式 1', {exact:true})).toHaveCount(2)
  await expect(dialog.getByRole('button', {name:'保存并重新核算',exact:true})).toBeDisabled()
  await dialog.getByText('近端碳之后切分', {exact:true}).click()
  await dialog.getByRole('button', {name:'应用此类 3 条',exact:true}).click()
  await expect(dialog.getByText('已填写 3 条通过还原的取值，保存后更新草稿。', {exact:true})).toBeVisible()
  await dialog.getByRole('button', {name:'保存并重新核算',exact:true}).click()
  await page.unroute(splitPath)
  await confirmImpact(page,'还原一致 1 → 4 / 4')
  await expect(coverageCount(page)).toHaveText('4 / 4', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
  await expect(review).toHaveCount(0)
  await edit.click()
  await expect(canvas.getByText('R3b', {exact:true})).toBeVisible({timeout:15000})
  await editor.getByRole('button', {name:'取消',exact:true}).click()

  const linked = draft.locator('button[data-text-fragment="O"]')
  const project = await (await page.request.get(root)).json()
  const current = await (await page.request.get(root+'/revisions/'+project.project.head_id)).json()
  const definition = current.stage1_draft.body.find(block=>block.fragment_edit?.linked_site===3)
  const original = definition.text_fragments.O.smiles
  expect(original).toContain('O')
  expect(original.match(/\[\*:\d+\]/g)).toHaveLength(2)
  await linked.click()
  await expect(editor.getByTestId('canvas')).toBeVisible()
  await editor.getByRole('button', {name:'通过 SMILES 载入结构',exact:true}).click()
  await editor.getByLabel('结构 SMILES').fill(original.replace('O','S'))
  await editor.getByRole('button', {name:'载入画布',exact:true}).click()
  const changed = page.waitForResponse(response=>response.url().endsWith('/fragment')&&response.request().method()==='POST')
  await save.click()
  const response = await changed
  expect(response.status()).toBe(409)
  expect(response.request().postDataJSON()).toMatchObject({group:'链',linked_site:3})
  await confirmImpact(page,'还原一致 4 → 0 / 4')
  await expect(coverageCount(page)).toHaveText('0 / 4', {timeout:15000})
})

test('先核对 AI 归类再整批采用，环内剩余分子可一起保留原通式', async ({page}, testInfo) => {
  const name = 'AI 归类与原通式保留'
  const id = await openProject(page,name)
  const root = '/api/projects/'+id
  const headers = {'X-Markush-Request':'1'}
  const imported = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'chain.csv',mimeType:'text/csv',
    buffer:Buffer.from('id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OCCN)cc1\nC,Oc1ccc(OCCN)cc1\nM,Oc1ccc(OC)cc1\nE,Oc1ccc(OC2CC2)cc1\n'),
  }}})
  expect(imported.ok()).toBe(true)
  const {batch_id}=await imported.json()
  const prior=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups:[{
    name:'链',core:'Oc1ccc([*:3][*:8])cc1',assignments:Object.fromEntries([
      ['A','NC[*:1]'],['B','NCC[*:1]'],['C','NCC[*:1]'],['M','C[*:1]'],['E','C1CC1[*:1]'],
    ].map(([key,tail])=>[key,['R3=O([*:1])[*:3]','R8='+tail]])),
  }]}})
  expect(prior.ok()).toBe(true)
  const original=await prior.json()
  await expect.poll(async()=> (await (await page.request.get(root+'/jobs/'+original.job_id)).json()).status).toBe('done')
  const edited=await coreEdit(page, root+'/revisions/'+original.revision_id+'/core',{headers,data:{
    group:'链',replacement:'Oc1ccc([*:3][*:8][*:9])cc1',
  }})
  expect(edited.ok()).toBe(true)
  const next=await edited.json()
  const path=root+'/revisions/'+next.revision_id
  await expect.poll(async()=> (await (await page.request.get(root+'/jobs/'+next.job_id)).json()).status).toBe('done')
  const {revision}=await (await page.request.get(path)).json()
  const group=revision.data.groups[0]
  const candidates=await (await page.request.post(path+'/linked-r-splits',{headers,data:{group:group.name}})).json()
  const example=candidates.pending_groups.find(item=>item.cuts.length>1)
  expect(example.ids).toEqual(['B','C'])
  const selected=Object.fromEntries(example.ids.map(key=>[key,group.assignments[key]]))
  const verified=await (await page.request.post(path+'/linked-r-splits',{headers,data:{
    group:group.name,assignments:selected,review_cut:example.cuts[0],
  }})).json()
  const mockClasses=[{label:'连接端附近的碳链',reason:'同类片段沿同一位置切开。',ids:example.ids,examples:[{...example,cut:example.cuts[0]}]}]
  await page.route('**'+path,async route=>{
    const response=await route.fetch()
    return route.fulfill({response,json:{...(await response.json()),linked_chain_report:{
      job_id:'visual-review',group:group.name,status:'ready',source:'workbuddy',assigned:2,
      classes:mockClasses,
    }}})
  })
  await page.route('**'+path+'/linked-r-splits/preview-ai',async route=>{
    expect(route.request().postDataJSON()).toEqual({job_id:'visual-review'})
    return route.fulfill({json:{classes:mockClasses,repair_preview:{
      before:2,after:4,total:5,protected:2,remaining:1,selected:2,can_apply:true,
      withheld_ids:[],issues:[],equivalent_ids:[],remaining_ids:['D'],reason:'',
      status:'needs_correction',scope_complete:false,extra_count:0,
    }}})
  })
  await page.route('**'+path+'/linked-r-splits/apply-ai',async route=>{
    expect(route.request().headers()['x-markush-preview']).toBeUndefined()
    expect(route.request().postDataJSON()).toEqual({job_id:'visual-review',selected_ids:['B','C']})
    const response=await page.request.post(root+'/revisions',{headers,data:{
      ...revision.data,parent_id:next.revision_id,groups:[{...group,assignments:{...group.assignments,...verified.assignments}}],
    }})
    return route.fulfill({response})
  })
  let progressStage='waiting'
  const mockProjectProgress=async route=>{
    const response=await route.fetch()
    const data=await response.json()
    const checking=progressStage==='checking'
    return route.fulfill({response,json:{...data,jobs:[{
      id:'visual-review',target:next.revision_id,kind:'linked_chain_ai',
      status:progressStage==='done'?'done':'running',
      progress:checking?'正在逐条还原检查':'正在等待 WorkBuddy 返回归类建议',
      timing:{started_at:Math.floor(Date.now()/1000),completed:checking?1:0,total:checking?2:0},
    },...data.jobs]}})
  }
  await page.route('**'+root,mockProjectProgress)
  await page.reload()
  await openSystemPaper(page)
  const taskProgress=page.getByRole('progressbar',{name:'AI 归类与还原进度'})
  await expect(taskProgress).toHaveJSProperty('position',-1)
  await page.getByRole('region',{name:'AI 归类进度',exact:true}).screenshot({path:testInfo.outputPath('ai-chain-waiting.png')})
  progressStage='checking'
  await expect(taskProgress).toHaveJSProperty('position',0.5)
  await expect(page.getByText('已还原检查 1 / 2 条候选',{exact:true})).toBeVisible()
  await page.getByRole('region',{name:'AI 归类进度',exact:true}).screenshot({path:testInfo.outputPath('ai-chain-progress.png')})
  progressStage='done'
  await expect(taskProgress).toHaveCount(0)
  await page.unroute('**'+root,mockProjectProgress)
  const report=page.getByRole('region',{name:'AI 归类结果',exact:true})
  await report.getByText('连接端附近的碳链',{exact:true}).click()
  await expect(report.getByText('原片段',{exact:true})).toBeVisible()
  await expect(report.getByRole('textbox',{name:'串联变量分配要求'})).toHaveCount(0)
  await report.getByRole('button',{name:'分法不合适？调整分法',exact:true}).click()
  await expect(report.getByRole('textbox',{name:'串联变量分配要求'})).toBeVisible()
  await expect(report.getByRole('button',{name:'不用 AI，手动选拆分方式',exact:true})).toBeVisible()
  await page.route('**'+path+'/linked-r-splits',async route=>{
    expect(route.request().headers()['x-markush-preview']).toMatch(/^[a-f0-9]{32}$/)
    expect(route.request().postDataJSON()).toMatchObject({ai_classify:true})
    await route.fulfill({json:{classes:mockClasses}})
  },{times:1})
  await report.getByRole('textbox',{name:'串联变量分配要求'}).fill('先核对连接位')
  await report.getByRole('button',{name:'按要求重新归类',exact:true}).click()
  await expect(report).toContainText('按要求调整的建议')
  await report.getByRole('button',{name:'返回默认建议',exact:true}).click()
  await report.getByRole('button',{name:'收起调整',exact:true}).click()
  await expect(report.getByRole('textbox',{name:'串联变量分配要求'})).toHaveCount(0)
  await report.screenshot({path:testInfo.outputPath('ai-review-desktop.png')})
  await page.setViewportSize({width:560,height:930})
  await report.screenshot({path:testInfo.outputPath('ai-review-narrow.png')})
  expect(await report.evaluate(node=>node.scrollWidth<=node.clientWidth)).toBe(true)
  await page.setViewportSize({width:1440,height:960})
  await report.getByRole('button',{name:/^采用 \d+ 条并重算$/}).click()
  await expect(coverageCount(page)).toHaveText('4 / 5', {timeout:15000})
  await expect(page.getByText('1 条分子待核对',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'处理剩余分子',exact:true}).click()
  const remaining=page.getByRole('dialog',{name:'设置相连变量拆分'})
  await remaining.getByText('1 条可按原通式整批保留',{exact:true}).click()
  await remaining.screenshot({path:testInfo.outputPath('keep-original-formula.png')})
  await remaining.getByRole('button',{name:'采用两条通式并重算',exact:true}).click()
  await confirmImpact(page,'还原一致 4 → 5 / 5')
  await expect(coverageCount(page)).toHaveText('5 / 5', {timeout:15000})
})

test('相连变量按位置一键拆分，同位置不同基团自动汇总并支持智能分配', async ({ page }) => {
  const name = '按位置拆分同位置异基团'
  const project = await openProject(page, name)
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

  // Explicitly select the near-core cut. Other positions may also round-trip.
  const edited = await coreEdit(page, root + '/revisions/' + rev1 + '/core', {
    headers,
    data: {group: decResult.groups[0].name, replacement: 'Cc1ncc([*:3][*:5])cc1', format: 'smiles',
      position_strategy:'after_unit_1'},
  })
  expect(edited.ok()).toBe(true)
  const {job_id: covJob2} = await edited.json()
  for (let i = 0; i < 60; i++) {
    const j = await (await page.request.get(root + '/jobs/' + covJob2)).json()
    if (j.status === 'done') break
    await page.waitForTimeout(100)
  }

  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region', {name: /基础.*权利要求草稿/})
  await expect(coverageCount(page)).toHaveText('5 / 5', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
  await expect(draft.locator('.draft-line.limit').filter({hasText: /R3选自/})).toHaveCount(1)
  await expect(draft.locator('.draft-line.limit').filter({hasText: /R5选自/})).toHaveCount(1)

  await page.route('**/linked-r-splits',async route=>{
    const body = route.request().postDataJSON()
    if (!body.review_exceptions) {
      const response = await route.fetch()
      return route.fulfill({response,json:{...await response.json(),exception_ai_available:true}})
    }
    expect(Object.keys(body.assignments)).toEqual(['A5'])
    expect(Object.keys(body.local_assignments).sort()).toEqual(['A1','A2','A3','A4'])
    const url = route.request().url()
    const data = {group:body.group,assignments:body.assignments,remerge:true}
    const candidates = await (await page.request.post(url,{headers,data:{...data,strategy:'after_first_ring'}})).json()
    const [pending] = candidates.pending_groups
    const ring = pending.cuts.find(item=>item.kind==='ring_hydrogen')
    const cut = [ring.near,ring.far]
    const verified = await (await page.request.post(url,{headers,data:{...data,review_cut:cut}})).json()
    return route.fulfill({json:{assignments:verified.assignments,remaining_groups:0,summary:'核对环上位置',
      recommendations:[{...pending,sites:['R3','R5'],cut,kind:'ring_hydrogen'}]}})
  })

  // Open 调整取代基拆分位置 -> position tab is active by default, showing multi-group summaries
  await draft.getByRole('button', {name: '调整取代基拆分位置', exact:true}).click()
  const dialog = page.getByRole('dialog', {name: '设置相连变量拆分', exact:true})
  await expect(dialog.getByRole('tab', {name: '按位置拆分（推荐）', exact:true})).toHaveAttribute('aria-selected', 'true')
  await expect(dialog.getByText(/含 1 条 2 段片段、4 条 3\+ 段片段/)).toBeVisible()

  // Switch in 1 click to 切在第 1 个基团段后 (captures both -NH- and -O- into R3!)
  await dialog.getByRole('radio', {name: /切在第 1 个基团段后/}).click()
  await expect(dialog.getByText('R3 位置汇总（共 2 种）')).toBeVisible()
  await dialog.getByRole('button', {name: '按此位置一键拆分 5 条', exact:true}).click()
  await expect(dialog.getByRole('status')).toContainText('已拆分并核对 5 条分子')
  await expect(dialog.getByRole('status')).not.toContainText('模型建议')

  await dialog.getByRole('radio', {name: /切在第 1 个环系后/}).click()
  await dialog.getByRole('button', {name: '按此位置一键拆分 4 条', exact:true}).click()
  await expect(dialog.getByText('待确认 1 条（1 组）', {exact:true})).toBeVisible()
  await dialog.getByRole('tab', {name: '按相同片段拆分', exact:true}).click()
  await expect(dialog.getByText(/已完成全部 5 个分子的拆分/)).toBeVisible()
  await dialog.getByRole('tab', {name: '按位置拆分（推荐）', exact:true}).click()
  await dialog.getByText('待确认 1 条（1 组）', {exact:true}).click()
  await expect(dialog.getByText('A5', {exact:true})).toBeVisible()
  const exceptions = dialog.getByRole('region',{name:'环上 H 位点建议'})
  await exceptions.getByRole('button',{name:'让 AI 分析待确认的分子',exact:true}).click()
  await exceptions.getByText('环上 H 位点建议',{exact:true}).click()
  await expect(dialog.locator('.linked-r-original-box').getByText('A5',{exact:true})).toBeVisible()
  await exceptions.getByRole('button',{name:'应用此组 1 条',exact:true}).click()
  await expect(dialog.getByText('已填写 1 条通过还原的取值，保存后更新草稿。',{exact:true})).toBeVisible()
  await expect(exceptions).toHaveCount(0)

  // Also test 自动分配各 R 位取代基 with preference note
  await dialog.getByLabel('多段拆分偏好', {exact:true}).fill('连接基和第一个环归 R3，外侧基团归 R5')
  await dialog.getByRole('button', {name: '自动分配各 R 位取代基', exact:true}).click()
  await expect(dialog.getByRole('status')).toContainText('已拆分并核对 5 条分子')
  await expect(dialog.getByRole('status')).toContainText(/模型建议 \d+ 条，本地规则 \d+ 条/)

  await dialog.getByRole('button', {name: '保存并重新核算', exact:true}).click()
  await expect(dialog).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('5 / 5', {timeout:15000})
  await expect(draft.getByRole('region',{name:'相连变量处理'})).toHaveCount(0)
})

test('两个独立支链分段分别确认后才保存整条还原结果', async ({page}) => {
  const name = '合成案例 · 两个独立歧义支链'
  const project = await openProject(page,name)
  const root = '/api/projects/'+project
  const headers = {'X-Markush-Request':'1'}
  const upload = await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'two-branches.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,Fc1nc(OCC)ccc1NCC\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const initial = await page.request.post(root+'/revisions',{headers,data:{
    batch_id,stage:1,title:name,groups:[{name:'series',core:'Fc1nc([*:3])ccc1[*:8]',
      assignments:{A:['CCO[*:3]','CCN[*:8]']}}],
  }})
  expect(initial.ok()).toBe(true)
  const {revision_id} = await initial.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('1 / 1')

  const changed = await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
    group:'series',replacement:'Fc1nc([*:3][*:9])ccc1[*:8][*:12]',
  }})
  expect(changed.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('0 / 1')
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.getByRole('button',{name:'批量处理切分',exact:true}).click()
  const dialog = page.getByRole('dialog',{name:'设置相连变量拆分'})
  await expect(dialog.getByRole('tab',{name:'按端点拆分',exact:true})).toHaveAttribute('aria-selected','true')
  const save = dialog.getByRole('button',{name:'保存并重新核算',exact:true})
  await expect(save).toBeDisabled()
  await dialog.getByText('待确认 1 条（1 组）',{exact:true}).click()
  const firstSegment = dialog.locator('.linked-r-original-box').last()
  await expect(firstSegment).toContainText('R3')
  await expect(firstSegment).toContainText('R9')
  await expect(dialog.getByRole('button',{name:/对此组采用拆分方式 \d+/})).toHaveCount(2)
  await dialog.getByRole('button',{name:'对此组采用拆分方式 1',exact:true}).click()
  await expect(dialog.getByText('已暂存当前段的拆分方式。1 条还需确认其他相连段，整条还原通过后才会写入草稿。',{exact:true})).toBeVisible()
  await expect(save).toBeDisabled()
  await expect(dialog.getByText('待确认 1 条（1 组）',{exact:true})).toBeVisible()

  const pending = dialog.getByText('待确认 1 条（1 组）',{exact:true})
  if (!await pending.locator('..').evaluate(node=>node.open)) await pending.click()
  const secondSegment = dialog.locator('.linked-r-original-box').last()
  await expect(secondSegment).toContainText('R8')
  await expect(secondSegment).toContainText('R12')
  await expect(dialog.getByRole('button',{name:/对此组采用拆分方式 \d+/})).toHaveCount(2)
  await dialog.getByRole('button',{name:'对此组采用拆分方式 1',exact:true}).click()
  await expect(dialog.getByRole('status').filter({hasText:'本组 1 / 1 条通过结构还原检查。'})).toBeVisible()
  await expect(save).toBeEnabled()

  await dialog.getByRole('tab',{name:'单独调整拆分方式',exact:true}).click()
  await expect(dialog.getByRole('status').filter({hasText:'已填写 1 / 1'})).toBeVisible()
  for (const site of ['R3','R9','R8','R12'])
    await expect(dialog.getByLabel(`${site} 取值`,{exact:true})).toBeVisible()
  await save.click()
  await expect(dialog).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('1 / 1')
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText('系统正文覆盖编号 1 / 1',{exact:true})).toBeVisible()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('1 / 1')
})

test('覆盖差异可直达第二组非首条分子的逐编号修正并重新核算', async ({page}) => {
  const name='合成案例 · 失败分子直达修正'
  const project = await openProject(page,name)
  const root='/api/projects/'+project
  const headers={'X-Markush-Request':'1'}
  const upload=await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'repair-direct.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,Fc1ccccc1\nB,Clc1ncccc1\nC,CCc1ncccc1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id}=await upload.json()
  const saved=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups:[
    {name:'第一组',core:'[*:1]c1ccccc1',assignments:{A:['F[*:1]']}},
    {name:'第二组',core:'[*:2]c1ncccc1',assignments:{B:['F[*:2]'],C:['CC[*:2]']}},
  ]}})
  expect(saved.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('2 / 3')
  const differences=page.getByRole('heading',{name:'分子归类与覆盖核对',exact:true}).locator('xpath=../../..')
  await expect(differences.locator('.finding-group')).toHaveCount(1)
  await expect(differences.locator('.finding-row')).toHaveCount(0)
  await differences.getByRole('button',{name:'逐分子明细'}).click()
  const failedRow=differences.getByText('分子 B',{exact:true}).locator('xpath=../..')
  await expect(failedRow.getByRole('button',{name:'定位',exact:true})).toBeVisible()
  await failedRow.getByRole('button',{name:'修正取值',exact:true}).click()

  const editor=page.getByRole('dialog',{name:'编辑基础 Markush规则',exact:true})
  const secondGroup=editor.getByRole('button',{name:'第二组 · 2 条分配',exact:true})
  await expect(secondGroup).toHaveAttribute('aria-pressed','true')
  const focused=editor.getByRole('region',{name:'修正分子 B',exact:true})
  await expect(focused.getByRole('img',{name:'分子 B 原始结构',exact:true})).toBeVisible()
  await expect(focused).toContainText('Clc1ncccc1')
  await expect(focused).toContainText('F[*:2]')
  const value=editor.getByRole('textbox',{name:'分子 B 的取代基',exact:true})
  await expect(value).toHaveValue('F[*:2]')
  await value.fill('Cl[*:2]')
  await editor.getByRole('button',{name:'另存新版本并核验',exact:true}).click()
  await expect(editor).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  await expect(differences).toContainText('分子分组无差异')
  await expect(differences.getByText('分子 B',{exact:true})).toHaveCount(0)
})

test('相连变量还原失败由 abnormal_rows 驱动拆分方式建议并复用请求缓存', async ({page}) => {
  const name='合成案例 · 相连变量异常直达拆分方式'
  const project = await openProject(page,name)
  const root='/api/projects/'+project
  const headers={'X-Markush-Request':'1'}
  const upload=await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'linked-fail.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\nA,Fc1ccc(OCC)cc1\nB,Fc1ccc(OCCC)cc1\nC,Fc1ccc(OCCCC)cc1\n'),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id}=await upload.json()
  const saved=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups:[
    {name:'相连组',core:'Fc1ccc([*:1][*:2])cc1',assignments:{
      A:['R1=O([*:1])[*:3]','R2=CC[*:3]'],
      B:['R1=O([*:1])[*:3]','R2=CC[*:3]'],
      C:['R1=O([*:1])[*:3]','R2=CC[*:3]'],
    }},
  ]}})
  expect(saved.ok()).toBe(true)

  let linkedRRequests=0
  page.on('request',req=>{
    if (req.url().includes('/api/structure/linked-r')) linkedRRequests+=1
  })
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('1 / 3')
  const differences=page.getByRole('heading',{name:'分子归类与覆盖核对',exact:true}).locator('xpath=../../..')
  await expect(differences.locator('.finding-group')).toHaveCount(1)
  await expect(differences.locator('.finding-row')).toHaveCount(0)
  await differences.getByRole('button',{name:'逐分子明细'}).click()
  const rowB=differences.getByText('分子 B',{exact:true}).locator('xpath=../..')
  const rowC=differences.getByText('分子 C',{exact:true}).locator('xpath=../..')
  await expect(rowB.getByRole('button',{name:'查看拆分方式建议',exact:true})).toBeVisible()
  await expect(rowC.getByRole('button',{name:'查看拆分方式建议',exact:true})).toBeVisible()
  expect(linkedRRequests).toBeLessThanOrEqual(1)
  await rowB.getByRole('button',{name:'查看拆分方式建议',exact:true}).click()
  const dialog=page.getByRole('dialog',{name:'设置相连变量拆分'})
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button',{name:'取消',exact:true}).click()
})

test('多端点变量自动拆分双键三键与组合限定确认并导出Word', async ({page}) => {
  const name='合成案例 · 多端点可变键全流程'
  const project = await openProject(page,name)
  const root='/api/projects/'+project
  const headers={'X-Markush-Request':'1'}
  const upload=await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'standalone-bonds.csv',mimeType:'text/csv',buffer:Buffer.from(
      'id,SMILES\nA,Fc1ccc(C=Cc2ccncc2)cc1\nB,Clc1ccc(C#Cc2ccncc2)cc1\nC,Fc1ccc(COCc2ccncc2)cc1\n',
    ),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id}=await upload.json()
  const initial=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:name,groups:[
    {name:'主系列',core:'[*:2]c1ccc([*:1])cc1',assignments:{
      A:['F[*:2]','C(=Cc1ccncc1)[*:1]'],
      B:['Cl[*:2]','C(#Cc1ccncc1)[*:1]'],
      C:['F[*:2]','C(OCc1ccncc1)[*:1]'],
    }},
  ]}})
  expect(initial.ok()).toBe(true)
  const {revision_id}=await initial.json()
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const edited=await coreEdit(page, root+'/revisions/'+revision_id+'/core',{headers,data:{
    group:'主系列',replacement:'[*:2]c1ccc(C[*:1]Cc2ccncc2)cc1',
  }})
  expect(edited.ok(), await edited.text()).toBe(true)

  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const draft=page.getByRole('region',{name:/基础.*权利要求草稿/})
  await expect(draft).toContainText('双键')
  await expect(draft).toContainText('三键')

  // Enable write_combination_limits via RuleEditor UI so scope becomes exact and clean.
  await openFullRules(page)
  const editor=page.getByRole('dialog',{name:'编辑基础 Markush规则',exact:true})
  await editor.getByLabel('将允许组合作为取代基组合限制写入正文').check()
  await editor.getByRole('button',{name:'另存新版本并核验',exact:true}).click()
  await expect(editor).toHaveCount(0)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(draft.getByText('系统正文覆盖编号 3 / 3',{exact:true})).toBeVisible()
  await expect(draft.getByText(/结构核验通过/)).toBeVisible()

  // Confirm clean version, return to stage 1 tab, and verify exported Word file.
  await openApproval(page)
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  const reviewDialog=page.getByRole('dialog',{name:'记录人工复核',exact:true})
  await reviewDialog.getByRole('button',{name:/确认/}).click()
  await expect(reviewDialog).toHaveCount(0)
  await expect(page.getByRole('heading',{name:'参考专利与本案依据',exact:true})).toBeVisible()
  await page.getByRole('navigation',{name:'项目工作台'}).getByRole('button',{name:'基础通式',exact:true}).click()

  await openApproval(page)
  await expect(draft.getByRole('link',{name:'导出已确认稿 Word'})).toBeVisible()
  const wordHref=await draft.getByRole('link',{name:/^导出.*Word$/}).getAttribute('href')
  expect(wordHref).toBeTruthy()
  const wordResp=await page.request.get(wordHref.replace('chemdraw=true','chemdraw=false'))
  expect(wordResp.ok()).toBe(true)
  const wordBuf=await wordResp.body()
  expect(wordBuf.slice(0,2).toString()).toBe('PK')
  expect(wordBuf.length).toBeGreaterThan(5000)
})
test('按原片段自动归纳三层，返回不改稿，确认一次另存并保留每层追溯', async ({page},info)=>{
  const name='合成案例 · 三级归纳'
  const project = await openProject(page,name)
  const root='/api/projects/'+project
  const headers={'X-Markush-Request':'1'}
  const parts=['F','Cl','Br'].map(x=>'c1ccc(OCCc2ccc('+x+')cc2)cc1')
  const csv=['id,SMILES',...parts.map((s,i)=>'M'+i+',c1ccccc1-'+s)].join('\n')
  const upload=await page.request.post(root+'/imports',{headers,multipart:{file:{
    name:'tree.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
  }}})
  expect(upload.ok()).toBeTruthy()
  const {batch_id}=await upload.json()
  const assignments=Object.fromEntries(parts.map((s,i)=>['M'+i,['[*:2]'+s]]))
  const r=await page.request.post(root+'/revisions',{headers,data:{
    batch_id,stage:1,title:name,write_combination_limits:true,groups:[{name:'系列',core:'c1ccccc1[*:2]',assignments}],
  }})
  expect(r.ok()).toBeTruthy()
  const {revision_id}=await r.json()
  const head=async()=> (await (await page.request.get(root)).json()).project.head_id
  await page.reload()
  await openSystemPaper(page)
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const draft=page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.locator('.draft-line button[data-fragment="片段 A1"]').first().click()
  const start=page.getByRole('button',{name:'自动提取取代基的共同结构'})
  await start.click()
  const dialog=page.getByRole('dialog',{name:'分层拆分预览'})
  await expect(dialog.locator('section')).toHaveCount(3)
  await expect(dialog).toContainText('R2b → R2c')
  await expect.poll(()=>dialog.locator('img').evaluateAll(imgs=>imgs.length===12&&imgs.every(img=>img.naturalWidth>0))).toBeTruthy()
  await page.screenshot({path:info.outputPath('recursive.png')})
  await dialog.getByRole('button',{name:'返回画布'}).click()
  expect(await head()).toBe(revision_id)
  await start.click()
  await dialog.getByRole('button',{name:'另存分层拆分结果'}).click()
  await expect(dialog).toHaveCount(0)
  await expect(draft.getByLabel('已拆分的子 R 位')).toContainText('R2b → R2c')
  const next=await head()
  expect(next).not.toBe(revision_id)
  await page.reload()
  await openSystemPaper(page)
  await expect(draft.getByLabel('已拆分的子 R 位')).toContainText('R2b → R2c')
  await expect(coverageCount(page)).toHaveText('3 / 3')
  const trace=page.locator('.input-assignment-trace')
  await trace.getByText('核对拆分与位置',{exact:true}).click()
  await trace.getByText('查看子变量取值',{exact:true}).click()
  await expect(trace).toContainText('R2c')
})

async function compareSavedSchemes(page) {
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
}

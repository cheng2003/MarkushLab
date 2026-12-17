import { test, expect } from '@playwright/test'
import { coreEdit } from './stage1-actions.js'

const HEADERS = { 'X-Markush-Request': '1' }

test('推荐取代基拆分方案显示服务端阶段，Esc 只停止对应的只读预览',async({page},info)=>{
  const hints=[]
  await page.route('**/api/ai/prepare/*',async route=>{
    const request=route.request()
    expect(request.method()).toBe('POST')
    expect(request.headers()['x-markush-request']).toBe('1')
    expect(request.postData()).toBeNull()
    hints.push(request.url().split('/').pop())
    await route.fulfill({json:{ok:true}})
  })
  const {dialog,expectHeadUnchanged}=await openComparison(page,'推荐取代基拆分方案阶段与取消',{})
  const analyze=dialog.getByRole('button',{name:'推荐取代基拆分方案',exact:true})
  await analyze.focus()
  await expect.poll(()=>hints).toEqual(['standard','chain'])
  let release,request
  const gate=new Promise(resolve=>{release=resolve})
  await page.route('**/linked-r-splits',async route=>{
    if (!route.request().postDataJSON().ai_classify) return route.fallback()
    request=route.request()
    await gate
    await route.fulfill({json:{classes:[],note:'迟到的建议'}}).catch(()=>{})
  })
  const status=dialog.locator('header .action-status')
  let stage='local'
  await page.route('**/api/ai/previews/*',async route=>{
    expect(route.request().url().split('/').pop()).toBe(request.headers()['x-markush-preview'])
    await route.fulfill({json:{stage}})
  })
  try {
    await analyze.click()
    await expect(analyze).toBeDisabled()
    await expect(status).toContainText('本机正在核对结构和候选')
    const id=request.headers()['x-markush-preview']
    expect(id).toMatch(/^[a-f0-9]{32}$/)
    for (const [phase,text] of [['queued','排队'],['starting','启动 WorkBuddy'],['waiting','等待 WorkBuddy 响应'],
      ['analyzing','WorkBuddy 正在分析'],['verifying','本机正在复验结果']]) {
      stage=phase
      await expect(status).toContainText(text)
    }
    await expect(status).toContainText('已用')
    await page.screenshot({path:info.outputPath('verify-stage.png')})
    const cancelled=page.waitForResponse('**/api/ai/previews/'+id+'/cancel')
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    const response=await cancelled
    expect(response.ok()).toBe(true)
    expect(response.request().headers()['x-markush-request']).toBe('1')
    // A real cancel that precedes the preview POST also prevents a late local request.
    const replay=await page.request.post(request.url(),{
      headers:{...HEADERS,'X-Markush-Preview':id},data:{group:'G'},
    })
    expect(replay.status()).toBe(409)
    expect((await replay.json()).detail).toContain('停止')
  } finally { release() }
  await expectHeadUnchanged()
})

test('单轮无整批候选时说明未调用 AI，关闭可立即中止下一次等待',async({page})=>{
  const {dialog,results,expectHeadUnchanged}=await openComparison(page,'单轮空候选关闭',{
    candidates:0,trials:[],rounds:0,model_status:'local',selected:null,preselected:null,
    note:'没有可比较的常规拆分方式。',differences:[],local_selected:null,local_preview:null,
  })
  const single=dialog.getByRole('button',{name:'AI 单次推荐'})
  await single.click()
  await expect(results).toContainText('未调用 AI')
  let release
  const gate=new Promise(resolve=>{release=resolve})
  await page.route('**/linked-r-splits/compare',async route=>{
    await gate
    await route.fulfill({json:{trials:[],note:'迟到建议'}}).catch(()=>{})
  })
  try {
    const started=page.waitForRequest('**/linked-r-splits/compare')
    await single.click()
    const id=(await started).headers()['x-markush-preview']
    expect(id).toMatch(/^[a-f0-9]{32}$/)
    await expect(single).toBeDisabled()
    await expect(dialog.getByRole('button',{name:'停止等待'})).toHaveCount(0)
    const cancelled=page.waitForResponse('**/api/ai/previews/'+id+'/cancel')
    await dialog.getByRole('button',{name:'关闭',exact:true}).click()
    await expect(dialog).toHaveCount(0)
    expect((await cancelled).ok()).toBe(true)
  } finally { release() }
  await expectHeadUnchanged()
})

test('WorkBuddy 结构授权仅用于本次比较，后续请求默认不携带授权', async ({page})=>{
  // openComparison 将模型请求转为本机预览，再返回模拟结果。
  const {dialog,results,comparisons,expectHeadUnchanged} = await openComparison(page,'合成结构授权单次',{})
  const consent = dialog.getByRole('checkbox',{name:/仅本次比较向 WorkBuddy/})
  await expect(consent).not.toBeChecked()
  await consent.check()
  await dialog.getByRole('button',{name:'AI 单次推荐',exact:true}).click()
  await expect(results).toBeVisible()
  expect(comparisons[0]).toMatchObject({use_model:true,model_mode:'single',include_structures:true})
  await expect(consent).not.toBeChecked()
  await dialog.getByRole('button',{name:'AI 多轮分析',exact:true}).click()
  // Wait for the second intercepted response to render before closing its page.
  await expect(results).toBeVisible()
  await expect(dialog.getByRole('button',{name:'AI 多轮分析',exact:true})).toBeEnabled()
  expect(comparisons).toHaveLength(2)
  expect(comparisons[1]).toMatchObject({use_model:true,model_mode:'multi',include_structures:false})
  await expect(consent).not.toBeChecked()
  await expectHeadUnchanged()
})

async function createChainProject(page, name) {
  await page.goto('/')
  await page.getByLabel('账号', { exact: true }).fill('browser-test')
  await page.getByLabel('密码', { exact: true }).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('button', { name: '新建项目', exact: true }).last().click()
  await page.getByLabel('项目名称', { exact: true }).fill(name)
  await page.getByRole('button', { name: '创建项目', exact: true }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  const project = await page.getByRole('option', { name, exact: true }).getAttribute('data-project')
  const root = '/api/projects/' + project
  const upload = await page.request.post(root + '/imports', {
    headers: HEADERS,
    multipart: {
      file: {
        name: 'synthetic-chain.csv',
        mimeType: 'text/csv',
        buffer: Buffer.from('id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OCCN)cc1\nC,Oc1ccc(OCCN)cc1\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { batch_id } = await upload.json()

  const saved = await page.request.post(root + '/revisions', {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: name,
      groups: [{
        name: 'G',
        core: 'Oc1ccc([*:3][*:8])cc1',
        assignments: {
          A: ['R3=O([*:3])[*:1]', 'R8=NC[*:1]'],
          B: ['R3=O([*:3])[*:1]', 'R8=NCC[*:1]'],
          C: ['R3=O([*:3])[*:1]', 'R8=NCC[*:1]'],
        },
      }],
    },
  })
  expect(saved.ok()).toBe(true)
  const { revision_id } = await saved.json()
  const revisionPath = root + '/revisions/' + revision_id
  await expect.poll(async () => {
    const response = await page.request.get(revisionPath)
    return (await response.json()).job?.status
  }).toBe('done')

  const edited = await coreEdit(page, revisionPath + '/core', {
    headers: HEADERS,
    data: { group: 'G', replacement: 'Oc1ccc([*:3][*:8][*:9])cc1' },
  })
  expect(edited.ok()).toBe(true)
  const { revision_id: head } = await edited.json()
  return { root, head, splitPath: root + '/revisions/' + head + '/linked-r-splits' }
}

async function openComparison(page, name, modelReport) {
  const { root, head, splitPath } = await createChainProject(page, name)
  const comparisons = []
  await page.route('**' + splitPath, async route => {
    const payload = route.request().postDataJSON()
    if (payload.ai_assign || payload.ai_classify || payload.review_exceptions) {
      await route.abort()
      return
    }

    const response = await route.fetch({ maxRedirects: 0 })
    const catalog = await response.json()
    if (!response.ok() || payload.summary_only || !catalog) {
      await route.fulfill({ response })
      return
    }
    await route.fulfill({ response, json: { ...catalog, ai_available: true } })
  })
  await page.route('**' + splitPath + '/compare', async route => {
    const payload = route.request().postDataJSON()
    comparisons.push(payload)
    const response = await route.fetch({
      maxRedirects: 0,
      postData: { ...payload, use_model: false, model_mode: 'multi' },
    })
    if (!payload.use_model || !response.ok()) {
      await route.fulfill({ response })
      return
    }
    const localReport = await response.json()
    await route.fulfill({ response, json: { ...localReport, ...modelReport } })
  })

  await page.reload()
  await page.getByRole('region', { name: /基础.*权利要求草稿/ })
    .getByRole('button', { name: '批量处理切分', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByText('比较其他拆分方式', { exact: true }).click()

  return {
    dialog,
    results: dialog.getByRole('region', { name: '拆分方式比较结果' }),
    comparisons,
    async expectHeadUnchanged() {
      const response = await page.request.get(root)
      expect(response.ok()).toBe(true)
      expect((await response.json()).project.head_id).toBe(head)
    },
  }
}

test('串联比较区区分本地算法比较和 AI 单轮推荐，本机规则拦截模型建议时保留本机优先方案', async ({ page }) => {
  const { dialog, results, comparisons, expectHeadUnchanged } = await openComparison(page, '合成串联单轮推荐', {
    local_selected: 1,
    model_selected: 2,
    selected: 1,
    preselected: 1,
    rounds: 1,
    note: '测试规则阻止覆盖',
    history: [{ tool: 'inspect', status: 'ok', round: 1 }],
    requires_review: true,
    model_status: 'overridden',
  })

  await dialog.getByRole('button', { name: '本地算法比较', exact: true }).click()
  await expect(results.getByRole('button', { name: /方案 [12]/ })).toHaveCount(2)
  expect(comparisons).toEqual([expect.objectContaining({ use_model: false })])

  await dialog.getByLabel('串联变量分配要求').fill('优先保留靠近母核的连接基')
  await expect(results).toHaveCount(0)
  await dialog.getByRole('button', { name: 'AI 单次推荐', exact: true }).click()
  await expect(results).toContainText('未计偏好时排序首项 1')
  expect(comparisons[1]).toMatchObject({
    use_model: true,
    model_mode: 'single',
    instruction: '优先保留靠近母核的连接基',
  })
  await expect(results).toContainText('模型建议方案 2')
  await expect(results).toContainText('测试规则阻止覆盖')
  const first = results.getByRole('button', { name: /方案 1/ })
  const second = results.getByRole('button', { name: /方案 2/ })
  await expect(first).toHaveAttribute('aria-pressed', 'true')
  await expect(second).toHaveAttribute('aria-pressed', 'false')
  await expectHeadUnchanged()

  await second.click()
  await expect(first).toHaveAttribute('aria-pressed', 'false')
  await expect(second).toHaveAttribute('aria-pressed', 'true')
  await expectHeadUnchanged()

  await dialog.getByLabel('串联变量分配要求').fill('优先将连接基留在中间位点')
  await expect(results).toHaveCount(0)
  await expectHeadUnchanged()
})

test('串联多轮分析弃权后可人工选择并排除整类，预览期间版本不变', async ({ page }) => {
  const { dialog, results, comparisons, expectHeadUnchanged } = await openComparison(page, '合成串联多轮弃权', {
    model_status: 'abstained',
    selected: null,
    preselected: null,
    model_selected: null,
    rounds: 1,
    note: '请确认切口',
    history: [{ tool: 'abstain', status: 'ok', round: 1 }],
  })

  await dialog.getByRole('button', { name: 'AI 多轮分析', exact: true }).click()
  await expect(results).toContainText('请确认切口')
  expect(comparisons).toEqual([expect.objectContaining({ use_model: true, model_mode: 'multi' })])
  const first = results.getByRole('button', { name: /方案 1/ })
  const second = results.getByRole('button', { name: /方案 2/ })
  await expect(first).toHaveAttribute('aria-pressed', 'false')
  await expect(second).toHaveAttribute('aria-pressed', 'false')
  await expectHeadUnchanged()

  await first.click()
  await expect(first).toHaveAttribute('aria-pressed', 'true')
  await expectHeadUnchanged()
  await dialog.locator('.chain-class-preview summary').first().click()
  await dialog.getByRole('button', { name: '这类留给人工', exact: true }).click()
  await expect(dialog.getByRole('button', { name: '取消保留 2 条', exact: true })).toBeVisible()
  await expect(results).toHaveCount(0)
  await expectHeadUnchanged()

  await dialog.getByRole('button', { name: '本地算法比较', exact: true }).click()
  await expect(results).toContainText('没有可比较的常规拆分方式')
  expect(comparisons[1]).toMatchObject({ use_model: false, excluded_ids: ['B', 'C'] })
  await expectHeadUnchanged()
})


test('模型给出顺序而本机不能证实偏好时不预选，仍可手工比较', async ({page})=>{
  const {dialog,results,expectHeadUnchanged}=await openComparison(page,'模型意见不预选',{
    model_selected:2,selected:2,preselected:null,rounds:1,model_status:'recommended',
    requires_review:true,note:'请手动选择。',
  })
  await dialog.getByLabel('串联变量分配要求').fill('倾向保留之前的习惯')
  await dialog.getByRole('button',{name:'AI 多轮分析'}).click()
  await expect(results).toContainText('模型建议方案 2')
  await expect(results.locator('button[aria-pressed=true]')).toHaveCount(0)
  const second=results.getByRole('button',{name:/方案 2/})
  await second.click()
  await expect(second).toHaveAttribute('aria-pressed','true')
  await expectHeadUnchanged()
})

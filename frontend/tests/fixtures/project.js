import {expect} from '@playwright/test'
import {readFile} from 'node:fs/promises'

const button=(page,name)=>page.getByRole('button',{name,exact:true})

export async function login(page) {
  await page.goto('/')
  const account=page.getByLabel('账号',{exact:true})
  await expect(account).toBeVisible({timeout:30000})
  await account.fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await expect(page.getByRole('button',{name:'账户菜单'})).toBeVisible({timeout:30000})
}

export async function createProject(page,title) {
  await openNewProject(page)
  await page.getByLabel('项目名称',{exact:true}).fill(title)
  const created=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/api/projects'))
  await button(page,'创建项目').click()
  const response=await created
  expect(response.ok()).toBeTruthy()
  await expect(page.getByText('导入后保存在当前项目。',{exact:false})).toBeVisible()
  return (await response.json()).id
}

export async function openNewProject(page){
  const newProject=button(page,'新建项目')
  await expect(newProject.or(button(page,'切换项目')).last()).toBeEnabled()
  if(await newProject.count()) await newProject.last().click()
  else {
    await button(page,'切换项目').click()
    await page.getByRole('dialog',{name:'切换项目'}).getByRole('button',{name:'新建项目',exact:true}).click()
  }
}

export async function openProject(page,title) {
  await login(page)
  return createProject(page,title)
}

export async function openDraftAction(page,name) {
  await button(page,'稿件操作').click()
  await button(page,name).click()
}

// Only for tests starting from an existing draft. Tests of adoption use individual clicks.
export async function importDraft(page,file) {
  await page.getByLabel('导入清单').setInputFiles(file)
  await button(page,'全自动生成').click()
  await page.getByRole('radio',{name:'系列分组',exact:true}).check()
  await button(page,'生成候选通式').click()
  await button(page,'核对整套分组').click({timeout:45000})
  await button(page,'创建基础稿').click()
  await expect(page.getByRole('table',{name:'取代基结构矩阵'})).toBeVisible({timeout:45000})
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
}

// Open the saved system manuscript, including its editable figures, from the workspace.
export async function openSystemPaper(page) {
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  await expandSystemPaper(page)
}

export async function expandSystemPaper(page) {
  const draft=page.getByRole('region',{name:'基础权利要求草稿'})
  await expect(draft).toBeVisible()
  const folded=draft.locator('details.draft-paper-fold:not([open]) > summary')
  if(await folded.count()) await folded.click()
  await expect(draft.locator('.draft-paper')).toBeVisible()
}

export async function openApproval(page){
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/取代基核对/}).click()
  await openDraftAction(page,'稿件审核')
}

export async function openAdvanced(page) {
  const details=page.locator('details.v2-replace').filter({has:page.getByText('高级设置',{exact:true})})
  await expect(details).toBeVisible()
  if(!await details.evaluate(element=>element.open)) await details.locator('summary').click()
}

export async function openScaffold(page) {
  const steps=page.getByRole('navigation',{name:'工作步骤'})
  await steps.getByRole('button',{name:/通式设计/}).click()
  await button(page,'我已有通式').click()
  await steps.getByRole('button',{name:/手动核对取代基/}).click()
  await expect(page.getByRole('region',{name:'手动核对取代基'})).toBeVisible()
}

export async function waitJob(page,root,id) {
  await expect.poll(async()=> (await (await page.request.get(root+'/jobs/'+id)).json()).status).toBe('done')
}

export async function downloadWord(page,link) {
  const [file]=await Promise.all([page.waitForEvent('download'),link.click()])
  expect(file.suggestedFilename()).toMatch(/\.docx$/)
  expect((await readFile(await file.path())).subarray(0,2).toString()).toEqual('PK')
  return file
}

// Simulate the client capability only. The test server stays local-only.
export async function enableMockModelUI(page) {
  await page.route(/\/api\/(me|login)$/,async route=>{
    const response=await route.fetch()
    if(!response.ok()) return route.fulfill({response})
    await route.fulfill({response,json:{...await response.json(),local_only:false}})
  })
  await page.route('**/api/ai/prepare/*',route=>route.fulfill({json:{ok:true}}))
}

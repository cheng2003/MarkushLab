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

// Only for tests starting from an existing draft. Tests of adoption use individual clicks.
export async function importDraft(page,file) {
  await page.getByLabel('导入清单').setInputFiles(file)
  await button(page,'全自动生成').click()
  await page.getByRole('radio',{name:'优先按系列分组',exact:true}).check()
  await button(page,'生成候选通式').click()
  await button(page,'核对整套分组').click({timeout:45000})
  await button(page,'创建基础稿').click()
  await expect(page.getByRole('table',{name:'取代基结构矩阵'})).toBeVisible({timeout:45000})
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await button(page,'比较通式方案').click()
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

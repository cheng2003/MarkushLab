import {openNewProject} from './fixtures/project.js'
import {expect,test} from '@playwright/test'
import {randomUUID} from 'node:crypto'
import {readFile} from 'node:fs/promises'
import {login} from './fixtures/project.js'
import {importBatch} from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Isolated workspace only')
test.use({viewport:{width:1366,height:768}})
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const step=(page,name)=>page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:new RegExp(name)})
const nav=page=>page.getByRole('navigation',{name:'项目工作台'})

async function dragFile(page,name,type,contents){
  await page.locator('.v2-drop').evaluate((target,{name,type,contents})=>{
    const transfer=new DataTransfer()
    transfer.items.add(new File([contents],name,{type}))
    target.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}))
  },{name,type,contents})
}

test('无项目导入校验、清单查看和进入通式设计',async({page},info)=>{
  await page.goto('/')
  await button(page,'注册新账号').click()
  const account='synthetic-'+randomUUID()+'@simcere.com'
  const password=process.env.MARKUSH_BROWSER_PASSWORD
  await page.getByLabel('公司邮箱',{exact:true}).fill(account)
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByLabel('确认密码',{exact:true}).fill(password)
  await button(page,'注册并登录').click()

  for(const name of ['基础通式','分层撰写','现有技术对照'])
    await expect(nav(page).getByRole('button',{name,exact:true})).toBeVisible()
  await expect(page.getByRole('navigation',{name:'工作步骤'}).getByRole('button')).toHaveCount(4)
  await expect(step(page,'正文与导出')).toBeVisible()
  await nav(page).getByRole('button',{name:'分层撰写',exact:true}).click()
  await expect(page.getByRole('status')).toContainText('请先新建项目或导入化合物')
  const template=page.getByRole('link',{name:'下载空白 Excel 模板'})
  const [download]=await Promise.all([page.waitForEvent('download'),template.click()])
  expect(download.suggestedFilename()).toBe('markush-molecules-template.xlsx')
  await download.saveAs(info.outputPath('download.xlsx'))
  const workbook=await readFile(info.outputPath('download.xlsx'))
  expect(workbook.subarray(0,2).toString()).toBe('PK')
  expect(workbook.equals(await readFile(new URL('../src/molecules-template.xlsx',import.meta.url)))).toBe(true)
  await expect(page.getByText(/试用案例|合成示例|载入示例/)).toHaveCount(0)

  const projects=async()=>(await (await page.request.get('/api/projects')).json()).length
  const initial=await projects()
  const input=page.getByLabel('导入清单',{exact:true})
  await input.setInputFiles({name:'unsupported.txt',mimeType:'text/plain',buffer:Buffer.from('test')})
  await expect(page.getByRole('alert')).toContainText('.csv 或 .xlsx')
  await expect.poll(projects).toBe(initial)
  await input.setInputFiles({name:'too-large.csv',mimeType:'text/csv',buffer:Buffer.alloc(5*1024*1024+1)})
  await expect(page.getByRole('alert')).toContainText('5 MB')
  await expect.poll(projects).toBe(initial)

  const body='ID,SMILES\nA,CCO\nB,OCC\nC,CCN\nD,not-smiles\n'
  const receipt=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  await dragFile(page,'synthetic-batch.csv','text/csv',body)
  const response=await receipt
  expect(response.ok()).toBeTruthy()
  const {batch_id,job_id}=await response.json()
  expect(job_id).toBeNull()
  const projectPath=new URL(response.url()).pathname.split('/imports')[0]
  const id=projectPath.split('/').pop()
  await expect(page.getByRole('heading',{name:'synthetic-batch'})).toBeVisible()
  const saved=await (await page.request.get('/api/projects/'+id)).json()
  expect(saved.project.head_id).toBeNull()
  expect(saved.jobs).toEqual([])
  expect(saved.batch.id).toBe(batch_id)
  const summary=page.locator('.v2-summary')
  await expect(summary).toContainText('4 条输入')
  await expect(summary).toContainText('有效 3 条')
  await expect(summary).toContainText('重复 1 条')
  await expect(summary).toContainText('异常 1 条')
  await step(page,'输入清单').click()
  const rows=page.getByRole('table').getByRole('row')
  await expect(rows).toHaveCount(5)
  await expect(input).toHaveCount(0)
  await expect(page.getByText('与编号 A 结构重复',{exact:true})).toBeVisible()
  const current=await (await page.request.get('/api/projects/'+id)).json()
  expect(current.batch.id).toBe(batch_id)
  await step(page,'通式设计').click()
  await expect(button(page,'我已有通式')).toBeVisible()
  await expect(button(page,'从代表分子开始')).toBeVisible()
  await expect(button(page,'全自动生成')).toBeVisible()
})

test('切换项目保留输入方案和历史说明',async({page})=>{
  await login(page)
  const title='synthetic-ui-'+randomUUID().slice(0,8)
  await openNewProject(page)
  const create=page.getByRole('dialog',{name:'新建项目'})
  await create.getByLabel('项目名称').fill(title)
  const created=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/projects'))
  await create.getByLabel('项目名称').press('Enter')
  const createResponse=await created
  expect(createResponse.ok()).toBeTruthy()
  expect(createResponse.request().postDataJSON()).toEqual({name:title})
  const projectA=(await createResponse.json()).id

  const imported=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  await page.getByLabel('导入清单',{exact:true}).setInputFiles({name:'stored-scheme.csv',mimeType:'text/csv',
    buffer:Buffer.from('ID,SMILES\nA,CCO\nB,CCN\n')})
  const batchId=(await (await imported).json()).batch_id
  await expect(button(page,'我已有通式')).toBeVisible()
  await button(page,'从代表分子开始').click()
  await button(page,'查看分子 B').click()
  await expect.poll(async()=>{
    const data=await (await page.request.get('/api/projects/'+projectA+'/workspace')).json()
    return [data.cursor.mode,data.cursor.line]
  }).toEqual(['representative',3])

  const legacyName='synthetic-legacy-'+randomUUID().slice(0,8)
  const legacy=await page.request.post('/api/projects',{headers:{'X-Markush-Request':'1'},
    data:{name:legacyName,description:'合成历史说明保留'}})
  expect(legacy.ok()).toBeTruthy()
  const projectB=(await legacy.json()).id
  await page.reload()
  const picker=button(page,'切换项目')
  await picker.click()
  const dialog=page.getByRole('dialog',{name:'切换项目'})
  await dialog.getByLabel('搜索项目').fill(legacyName)
  const legacyButton=page.locator('.pj-directory button').filter({hasText:legacyName})
  await expect(legacyButton).toContainText('审核人')
  await legacyButton.click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('heading',{name:legacyName})).toBeVisible()
  await expect.poll(async()=> (await (await page.request.get('/api/projects/'+projectB)).json()).project.description)
    .toBe('合成历史说明保留')
  await button(page,'项目管理').click()
  await expect(page.locator('.pj-pop')).not.toContainText('合成历史说明保留')
  await page.keyboard.press('Escape')

  await picker.click()
  const reopened=page.getByRole('dialog',{name:'切换项目'})
  await reopened.getByLabel('搜索项目').fill(title)
  const projectButton=page.locator('.pj-directory button').filter({hasText:title})
  await expect(projectButton).toContainText('审核人')
  await projectButton.click()
  await expect(reopened).toHaveCount(0)
  await page.reload()
  await expect(picker).toContainText(title)
  await expect(page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}))
    .toHaveAttribute('aria-current','step')
  await expect(page.locator('.v2-summary')).toContainText('2 条输入')
  await expect(button(page,'从代表分子开始')).toHaveAttribute('aria-pressed','true')
  await expect(button(page,'查看分子 B')).toHaveAttribute('aria-pressed','true')
  const restored=await (await page.request.get('/api/projects/'+projectA)).json()
  expect(restored.batch.id).toBe(batchId)
  await picker.click()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog',{name:'切换项目'})).toHaveCount(0)
})

test('重新读取项目期间切换步骤，迟到的响应不覆盖位置或回滚写入序号',async({page},info)=>{
  const {root,head,issues}=await importBatch(page,info)
  let pause,release
  const ready=new Promise(resolve=>{pause=resolve})
  const resume=new Promise(resolve=>{release=resolve})
  await page.route('**'+root+'/workspace',async route=>{
    const response=await route.fetch()
    const data=await response.json()
    pause()
    await resume
    data.batch.filename='refreshed-input.csv'
    await route.fulfill({response,json:data})
  },{times:1})
  const saved=()=>page.waitForResponse(r=>r.url().endsWith('/workspace/cursor')&&r.request().method()==='PUT')
  await button(page,'项目管理').click()
  await button(page,'重新读取项目').click()
  await ready
  const write=saved()
  await step(page,'输入清单').click()
  expect((await write).ok()).toBeTruthy()
  release()
  await expect(page.locator('.v2-inputs')).toContainText('refreshed-input.csv')
  const next=saved()
  await step(page,'通式设计').click()
  expect((await next).ok()).toBeTruthy()
  await page.reload()
  await expect(step(page,'通式设计')).toHaveAttribute('aria-current','step')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

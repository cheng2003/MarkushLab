import {test,expect} from '@playwright/test'
import {importBatch,recognizeFormula} from './fixtures/workspace-import.js'

test('建稿成功后读取失败时保留回执，重复读取不再提交',async({page},info)=>{
  let job,failPoll=false
  await page.route(/\/api\/projects\/[^/]+\/workspace$/,async route=>{
    const response=await route.fetch()
    const data=await response.json()
    if(data.batch&&!data.project.head_id){
      job={id:'draft-in-progress',kind:'scaffolds',target:data.batch.id,status:'running'}
      data.draft_in_progress=job
    }
    await route.fulfill({response,json:data})
  })
  await page.route('**/jobs/draft-in-progress',route=>route.fulfill(failPoll?
    {status:503,json:{detail:'合成旧任务失败'}}:{json:job}))
  const {head}=await importBatch(page,info,['COc1ccc(F)cc1','CCOc1ccc(F)cc1','CCCOc1ccc(F)cc1'])
  const click=name=>page.getByRole('button',{name,exact:typeof name==='string'}).click()
  await click('导入或粘贴通式')
  await recognizeFormula(page,'[*:1]Oc1ccc(F)cc1')
  await click('预览匹配结果')
  await expect(page.getByRole('region',{name:'匹配结果',exact:true})).toBeVisible()
  const create=page.getByRole('button',{name:/^(批量提取取代基并建稿|建稿并核对取代基|建待核对稿)/})
  if(!await create.isVisible())await click(/^(检查保存影响|保存部分稿…|核验并查看保存影响)$/)
  await expect(create).toBeEnabled()
  let attempts=0,reads=0
  page.on('request',req=>{if(req.url().endsWith('/drawing/apply'))attempts++})
  await page.route(/\/api\/projects\/[^/]+\/workspace$/,route=>{
    if(route.request().method()!=='GET'||++reads>2)return route.continue()
    return route.fulfill({status:503,json:{detail:'合成刷新失败 '+reads}})
  })
  const posted=page.waitForResponse(r=>r.url().endsWith('/drawing/apply'))
  await create.click()
  const receipt=await posted
  expect(receipt.status()).toBe(202)
  const revision=(await receipt.json()).revision_id
  const error=page.getByRole('alert').filter({hasText:'新版本已提交'})
  await expect(error).toContainText('合成刷新失败 1')
  const failed=page.waitForResponse(r=>r.url().endsWith('/jobs/draft-in-progress')&&r.status()===503)
  failPoll=true
  await (await failed).finished()
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))))
  await expect(error).toContainText('合成刷新失败 1',{timeout:3000})
  await expect(create).toHaveCount(0)
  await expect(page.getByRole('button',{name:'账户菜单'})).toBeVisible()
  await expect(page.getByRole('navigation',{name:'项目工作台'}).getByRole('button').first()).toBeDisabled()
  await expect(page.getByText(/请先保存|尚未保存/)).toHaveCount(0)
  await click('重新读取')
  await expect(error).toContainText('合成刷新失败 2')
  await click('重新读取')
  await expect(error).toHaveCount(0)
  await expect(page.locator('.ws-table')).toBeVisible()
  expect(await head()).toBe(revision)
  expect(attempts).toBe(1)
})

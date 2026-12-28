import {test, expect} from '@playwright/test'
import {importBatch,recognizeFormula} from './fixtures/workspace-import.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Local synthetic workspace only')
test('归档请求进行中不能通过 Escape 或遮罩关闭个人备选',async({page},info)=>{
  await importBatch(page,info,['NC(C)C#N','NC(CC)C#N'])
  await page.getByRole('button',{name:'导入或粘贴通式'}).click()
  await recognizeFormula(page,'NC([*:4])C#N')
  await page.getByRole('button',{name:'预览匹配结果'}).click()
  await expect(page.locator('.drawing-totals').first()).toBeVisible()
  await page.getByText('更多操作',{exact:true}).click()
  await page.getByRole('button',{name:'另存为备选'}).click()
  await page.getByLabel('方案名称').fill('合成测试方案')
  await page.getByRole('button',{name:'保存方案'}).click()
  await expect(page.getByText('已存入个人备选')).toBeVisible()
  await page.getByRole('button',{name:'回画布修改'}).click()
  await page.getByRole('button',{name:'关闭',exact:true}).click()
  await page.getByRole('button',{name:'暂存并退出'}).click()
  await page.getByRole('button',{name:'个人备选'}).click()
  let release
  const blocked=new Promise(resolve=>{release=resolve})
  let received
  const started=new Promise(resolve=>{received=resolve})
  await page.route('**/workspace/archive',async route=>{
    received()
    await blocked
    await route.continue()
  })
  try {
    await page.getByRole('button',{name:'删除草稿'}).first().click()
    await page.getByRole('button',{name:'确认删除草稿'}).first().click()
    await started
    const dialog=page.getByRole('dialog',{name:'个人备选'})
    await page.keyboard.press('Escape')
    await expect(dialog).toBeVisible()
    await page.locator('.overlay').last().dispatchEvent('mousedown')
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('button',{name:'关闭'})).toBeDisabled()
  } finally { release() }
  await expect(page.getByRole('button',{name:/查看归档（1/})).toBeEnabled()
})

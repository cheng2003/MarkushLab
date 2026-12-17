import { expect, test } from '@playwright/test'

test.use({viewport:{width:1366,height:768}})
const button=(owner,name)=>owner.getByRole('button',{name,exact:true})

async function trial(page,title) {
  await page.goto('/')
  await page.getByLabel('账号',{exact:true}).fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await button(page,'新建项目').last().click()
  const repeat=test.info().repeatEachIndex
  await page.getByLabel('项目名称',{exact:true}).fill(title+(repeat?' · 复验 '+repeat:''))
  await button(page,'创建项目').click()
  await page.getByLabel('Excel 或 CSV 分子文件').setInputFiles({
    name:'pairs.csv',mimeType:'text/csv',
    buffer:Buffer.from('编号,SMILES\nA,N#Cc1cc(F)cc(CNC)c1\nB,N#Cc1cc(F)cc(CNO)c1'),
  })
  const entry=button(page,'自定义通式并批量拆分')
  const modal=page.getByRole('dialog',{name:'自定义通式并批量拆分'})
  const warning=page.getByRole('dialog',{name:'还有未暂存的选择'})
  const input=modal.getByLabel('整批通式 SMILES')
  const choices=modal.getByRole('region',{name:'批量拆分结果'})
  const core='N#Cc1cc(F)cc([*:1][*:2])c1'
  await expect(page.getByRole('region',{name:'基础权利要求草稿'})).toBeVisible()
  await entry.click()
  await input.fill(core)
  await button(modal,'预览批量拆分结果').click()
  await expect(choices).toContainText('待选拆分方式 2 条')
  await expect(input).toBeHidden()
  async function reopen(label) {
    await expect(modal).toHaveCount(0)
    await entry.click()
    await button(modal,label).click()
    await expect(choices).toBeVisible()
  }
  return {choices,input,modal,warning,reopen,core}
}

test('手绘未暂存选择保护关闭、Esc 和遮罩，暂存失败后可重试，恢复后可明确放弃后续更改',async({page},info)=>{
  const {choices,modal,warning,reopen}=await trial(page,'手绘关闭保护')
  await page.keyboard.press('Escape')
  await reopen('恢复上次通式和候选')
  const image=choices.getByRole('img',{name:'预览通式'})
  await button(choices,'放大预览通式').click()
  expect((await image.boundingBox()).height).toBeGreaterThan(380)
  await page.screenshot({path:info.outputPath('expanded-core.png')})
  await button(choices,'收起通式大图').click()
  await button(choices,'采用拆分方式 1（2 条）').click()
  await expect(choices).not.toContainText('待选拆分方式 2 条')
  await expect(choices).toContainText('本图已选 2 / 2 条')
  await page.keyboard.press('Escape')
  await expect(warning).toContainText('逐条选择 2 条')
  await expect(button(warning,'继续核对')).toBeFocused()
  await page.screenshot({path:info.outputPath('guard.png')})
  await page.keyboard.press('Escape')
  await expect(warning).toHaveCount(0)
  await expect(modal).toContainText('拟采用 2 条')
  await page.mouse.click(5,5)
  await button(warning,'继续核对').click()
  await button(modal,'关闭').click()
  await expect(warning).toBeVisible()
  await page.route('**/drawing/draft',route=>route.fulfill({
    status:503,json:{detail:'暂存测试失败'},
  }),{times:1})
  await button(warning,'暂存并关闭').click()
  await expect(warning.getByRole('alert')).toContainText('本次选择仍在窗口中')
  await page.screenshot({path:info.outputPath('stash-failure.png')})
  await button(warning,'暂存并关闭').click()
  await reopen('恢复暂存的选择')
  const a=choices.getByLabel('单独调整 A')
  await expect(a).toHaveValue('O1')
  await button(modal,'关闭').click()
  await reopen('恢复暂存的选择')
  await a.selectOption('O2')
  await button(modal,'关闭').click()
  await button(warning,'放弃选择').click()
  await reopen('恢复暂存的选择')
  await expect(a).toHaveValue('O1')
})

test('修改通式前的选择可从关闭提示暂存，锁定和未预览修改不随之恢复',async({page})=>{
  const {choices,input,modal,warning,reopen,core}=await trial(page,'修改通式前的选择')
  await choices.getByLabel('单独调整 A').selectOption('O1')
  await expect(choices).toContainText('待选拆分方式 1 条')
  const lock=modal.getByLabel('锁定本次选择的 1 条分配结果')
  await lock.check()
  await button(modal,'修改通式和偏好').click()
  await input.fill('N#Cc1cc(F)cc([*:2])c1')
  await expect(choices).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(warning).toContainText('修改前的预览')
  await button(warning,'暂存修改前的选择并关闭').click()
  await reopen('恢复暂存的选择')
  await expect(choices.getByLabel('单独调整 A')).toHaveValue('O1')
  await expect(lock).not.toBeChecked()
  await button(modal,'修改通式和偏好').click()
  await expect(input).toHaveValue(core)
})

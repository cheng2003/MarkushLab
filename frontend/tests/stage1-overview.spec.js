import {openDraftAction,openProject,importDraft,openAdvanced} from './fixtures/project.js'
import { expect, test } from '@playwright/test'

const button=(root,name)=>root.getByRole('button',{name,exact:true})
async function start(page,title,csv) {
  await openProject(page,title)
  await importDraft(page,{
    name:'sample.csv',mimeType:'text/csv',buffer:Buffer.from('编号,SMILES\n'+csv+'\n'),
  })
  await expect(page.getByRole('heading',{name:'基础通式方案'})).toBeVisible({timeout:30000})
  await expect(page.locator('.revision-identity')).toHaveCount(0)
  await expect(page.locator('.revision-review')).toHaveCount(0)
}

test.afterEach(async({page})=>expect(await page.pageErrors()).toEqual([]))

test('操作等待提示区分本机与模型，失败后可重试，导出后清除',async({page},info)=>{
  await page.setViewportSize({width:1366,height:768})
  await start(page,'操作等待提示','A,N#Cc1cc(Cl)cc(CO)c1\nB,N#Cc1cc(Cl)cc(CN)c1')
  const status=page.locator('.action-status')
  const word=page.getByRole('link',{name:'导出待核对稿 Word'})
  let release
  const held=new Promise(resolve=>{release=resolve})
  await page.route(/\/word\?/,async route=>{
    await held
    await route.continue()
  },{times:1})
  const download=page.waitForEvent('download')
  await word.click()
  try {
    await expect(status).toContainText(/正在生成 Word 文档…已用 \d+ 秒/)
    await expect(status).toBeInViewport()
    await page.screenshot({path:info.outputPath('export-wait.png')})
  } finally { release() }
  await download
  await expect(status).toHaveCount(0)
  await openAdvanced(page)
  await button(page,'自定义通式并批量提取取代基').click()
  const modal=page.getByRole('dialog',{name:'自定义通式并批量提取取代基'})
  await modal.getByLabel('整批通式 SMILES').fill('N#Cc1cc(Cl)cc([*:17][*:26][*:32])c1')
  // Make AI controls visible in isolation. Never send the comparison to a model.
  await page.route('**/drawing',async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),ai_available:true}})
  },{times:1})
  await button(modal,'预览匹配结果').click()
  await modal.getByText('比较取代基提取方式',{exact:true}).click()
  const local=button(modal,'本地算法比较')
  const ai=button(modal,'AI 多轮分析')
  const compare='**/drawing/compare'
  const block=new Promise(resolve=>{release=resolve})
  await page.route(compare,async route=>{
    const model=route.request().postDataJSON().use_model
    if (model) {
      await block
      await route.fulfill({status:503,json:{detail:'模型暂不可用'}})
    } else {
      await route.continue()
    }
  })
  await ai.click()
  try {
    await expect(local).toBeDisabled()
    await expect(status).toContainText(/正在请求 WorkBuddy AI 多轮分析…已用 \d+ 秒/)
    await expect(modal).not.toContainText('请先选择拆分方式')
    await expect(modal.getByRole('button',{name:/^(查看保存影响|检查保存影响|重新检查)$/})).toBeDisabled()
    await modal.evaluate(el=>{el.scrollTop=el.scrollHeight})
    await expect(status).toBeInViewport()
    await page.screenshot({path:info.outputPath('model-wait.png')})
  } finally { release() }
  await expect(modal).toContainText('模型暂不可用')
  await expect(modal).toContainText('请先选择拆分方式')
  await expect(status).toHaveCount(0)
  await expect(ai).toBeEnabled()
  const localGate=new Promise(resolve=>{release=resolve})
  await page.route(compare,async route=>{
    await localGate
    await route.fallback()
  },{times:1})
  await local.click()
  try {
    await expect(status).toContainText('本机正在比较拆分方式')
    await expect(status).not.toContainText('WorkBuddy')
    await page.screenshot({path:info.outputPath('local-wait.png')})
  } finally { release() }
  await expect(modal.getByRole('region',{name:'拆分方式比较结果'})).toBeVisible()
  await expect(status).toHaveCount(0)
})

test('三种办公视口的双图、编号切换及权利要求覆盖范围快捷核对',async({page},info)=>{
  await start(page,'双图与组合入口','P1,Fc1nccc(C)c1\nP2,CCc1ccnc(F)c1\nP3,Cc1ccnc(Cl)c1')
  const overview=page.locator('.stage1-overview')
  await expect(overview).toContainText('整稿还原 3 / 3')
  await expect(overview).toContainText('系统正文覆盖 3 / 3')
  await expect(button(overview,'查看权利要求覆盖范围')).toHaveAttribute('title',/输入以外的结构/)
  await expect(overview).not.toContainText('输入以外的结构')
  await expect(overview).not.toContainText(/已核|已核完|额外结构|4 \/ 4 组/)
  await expect(page.getByRole('group',{name:'成文范围核算摘要'})).toHaveCount(0)
  const images=page.locator('.structure-card > .mol img')
  await expect(images).toHaveCount(2)
  for(const [width,height] of [[1366,768],[1920,1080],[1093,614]]) {
    await page.setViewportSize({width,height})
    await expect.poll(()=>images.evaluateAll(items=>items.every(img=>{
      const rect=img.getBoundingClientRect()
      return img.naturalWidth && rect.y>=0 && rect.bottom<=innerHeight && rect.height>=195
    }) && document.documentElement.scrollWidth===innerWidth)).toBe(true)
    await page.screenshot({path:info.outputPath('pair-'+width+'.png')})
  }
  const picker=page.getByLabel('选择分子',{exact:true})
  await expect(button(page,'上一分子')).toBeDisabled()
  await button(page,'下一分子').click()
  await expect(picker).toHaveValue('P2')
  await button(page,'放大原始分子').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.getByRole('img')).toHaveAttribute('src',await images.first().getAttribute('src'))
  await page.keyboard.press('Escape')
  await button(page,'上一分子').click()
  await expect(picker).toHaveValue('P1')
  await button(overview,'查看权利要求覆盖范围').click()
  await expect(page.locator('.scope-details')).toContainText('还覆盖 1 个输入以外的结构')
  const example=button(page,'放大额外结构 1')
  await expect(example).toBeInViewport()
  await example.click()
  await expect(dialog.getByRole('img')).toHaveAttribute('src',await example.getByRole('img').getAttribute('src'))
  await page.keyboard.press('Escape')
  await button(overview,'查看权利要求草稿').click()
  await expect(page.locator('.draft-paper')).toBeVisible()
  await expect(page.locator('.draft-inspector')).toBeHidden()
  await expect(page.getByRole('link',{name:'导出待核对稿 Word'})).toBeInViewport()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/取代基核对/}).click()
  await openDraftAction(page,'稿件审核')
  await button(page,'带差异确认').click()
  await expect(dialog).toContainText('发现 1 个额外结构')
  await expect(dialog).toContainText('不能直接续算')
  await expect(dialog).not.toContainText('额外覆盖 0')
  await expect(dialog.getByRole('checkbox')).not.toBeChecked()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('link',{name:'导出待核对稿 Word'})).toBeVisible()
})

test('桥接片段放大保留双端标记与连接方向',async({page})=>{
  await start(page,'片段放大与端点','A,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO')
  const section=page.getByRole('region',{name:'通式取代基'})
  await section.locator(':scope > details > summary').click()
  const trigger=button(section,'放大 R1、R2 的取代基')
  await expect(section.locator('.substituent span')).toHaveText('CH₂')
  await expect(trigger).toHaveCount(0)
  await section.getByLabel('查看取代基组合', { exact: true }).selectOption('1')
  const src=await trigger.getByRole('img').getAttribute('src')
  await trigger.click()
  const modal=page.getByRole('dialog',{name:'R1、R2 取代基'})
  await expect(modal.getByRole('img')).toHaveAttribute('src',src)
  await expect(modal).toContainText('波浪线端自左至右连接 R1、R2')
  await page.keyboard.press('Escape')
  await expect(trigger).toBeVisible()
})

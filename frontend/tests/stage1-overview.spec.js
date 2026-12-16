import { expect, test } from '@playwright/test'

const button=(root,name)=>root.getByRole('button',{name,exact:true})
async function start(page,title,csv) {
  await page.goto('/')
  await page.getByLabel('账号',{exact:true}).fill('browser-test')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await button(page,'新建项目').last().click()
  await page.getByLabel('项目名称',{exact:true}).fill(title)
  await button(page,'创建项目').click()
  await page.getByLabel('Excel 或 CSV 分子文件').setInputFiles({
    name:'sample.csv',mimeType:'text/csv',buffer:Buffer.from('编号,SMILES\n'+csv+'\n'),
  })
  await expect(page.getByRole('heading',{name:'基础通式方案'})).toBeVisible({timeout:30000})
  await expect(page.locator('.revision-review')).toHaveText('待人工复核')
}

test.afterEach(async({page})=>expect(await page.pageErrors()).toEqual([]))

test('三种办公视口的双图、编号切换及成文范围快捷核对',async({page},info)=>{
  await start(page,'双图与组合入口','P1,Fc1nccc(C)c1\nP2,CCc1ccnc(F)c1\nP3,Cc1ccnc(Cl)c1')
  const overview=page.locator('.stage1-overview')
  await expect(overview).toContainText('整稿回拼 3 / 3')
  await expect(overview).toContainText('成文命中 3 / 3')
  await expect(overview).toContainText('发现 1 个额外结构')
  await expect(overview).toContainText('已核 4 / 4 组')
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
  await button(overview,'查看组合').click()
  const example=button(page,'放大额外结构 1')
  await expect(example).toBeInViewport()
  await example.click()
  await expect(dialog.getByRole('img')).toHaveAttribute('src',await example.getByRole('img').getAttribute('src'))
  await page.keyboard.press('Escape')
  await button(overview,'查看正文').click()
  await expect(page.getByRole('link',{name:'导出待核对稿 Word'})).toBeInViewport()
  await button(page,'带差异确认').click()
  await expect(dialog).toContainText('发现 1 个额外结构')
  await expect(dialog).toContainText('不能直接续算')
  await expect(dialog).not.toContainText('额外覆盖 0')
  await expect(dialog.getByRole('checkbox')).not.toBeChecked()
  await page.keyboard.press('Escape')
  await expect(page.locator('.revision-review')).toHaveText('待人工复核')
})

test('桥接片段放大保留双端标记与连接方向',async({page})=>{
  await start(page,'片段放大与端点','A,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO')
  const section=page.getByRole('region',{name:'通式取代基'})
  await section.locator(':scope > details > summary').click()
  const trigger=button(section,'放大 R1、R2 的取代基')
  const src=await trigger.getByRole('img').getAttribute('src')
  await trigger.click()
  const modal=page.getByRole('dialog',{name:'R1、R2 取代基'})
  await expect(modal.getByRole('img')).toHaveAttribute('src',src)
  await expect(modal).toContainText('波浪线端自左至右连接 R1、R2')
  await page.keyboard.press('Escape')
  await expect(trigger).toBeVisible()
})

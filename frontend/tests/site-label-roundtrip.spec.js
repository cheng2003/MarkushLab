import { test, expect } from '@playwright/test'

test('环变量和普通 R 位反复改名后不交换分配结果', async ({page}, testInfo) => {
  await page.goto('/')
  await page.getByLabel('账号', {exact:true}).fill('browser-test')
  await page.getByLabel('密码', {exact:true}).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  const click = (root,name)=>root.getByRole('button',{name,exact:true}).last().click()
  await click(page,'登录')
  await click(page,'新建项目')
  await page.getByLabel('项目名称',{exact:true}).fill('环名专项')
  await click(page,'创建项目')
  const chooser = page.waitForEvent('filechooser')
  await page.getByRole('button',{name:/^导入(?:分子|新批次)$/}).click()
  await (await chooser).setFiles({name:'aliases.csv',mimeType:'text/csv',
    buffer: Buffer.from('id,SMILES\nM1,Cc1ncc(OC)cc1\nM2,CCc1ncc(OC)cc1\nM3,Cc1ncc(OCCC)cc1\n')})
  const draft = page.getByRole('region',{name:'基础权利要求草稿'})
  const editor = page.getByRole('dialog',{name:/编辑结构/})
  const canvas = editor.getByTestId('canvas')
  const coverage = page.locator('.stat').filter({hasText:'可还原原分子'}).locator('strong')
  const line = name => draft.locator('.draft-line').filter({hasText:name+'选自'})
  await expect(coverage).toHaveText('3 / 3')
  const original = await Promise.all(['R1','R2'].map(name=>line(name).innerText()))
  expect(original[0].split('选自')[1]).not.toBe(original[1].split('选自')[1])
  for (const [from,to,expected] of [['R1','环A',['环A','R2']],['R2','环B',['环A','环B']],['环A','R1',['R1','环B']]]) {
    await click(draft,'编辑结构 式（I-1）')
    await canvas.getByText(from,{exact:true}).first().click()
    const input = editor.getByRole('textbox',{name:'自定义变量名',exact:true})
    if(from==='R2'){
      await input.fill('环A')
      await click(editor,'应用到选中原子')
      await expect(editor.getByRole('alert')).toContainText('已存在变量 环A')
    }
    await input.fill(to)
    await click(editor,'应用到选中原子')
    await expect(canvas.getByText(to,{exact:true})).toBeVisible()
    await canvas.screenshot({path:testInfo.outputPath(to+'.png')})
    await click(editor,'保存并重新核算')
    await expect(editor).toHaveCount(0)
    await page.reload()
    await expect(coverage).toHaveText('3 / 3')
    for (const [index,name] of expected.entries()) {
      await expect(line(name)).toHaveText(original[index].replace('R'+(index+1), name))
    }
    await draft.screenshot({path:testInfo.outputPath('draft-'+to+'.png')})
  }
})

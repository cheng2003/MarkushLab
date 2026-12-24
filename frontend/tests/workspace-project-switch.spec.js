import {test, expect} from '@playwright/test'
import {createProject, openProject} from './fixtures/project.js'
import {reviewOrRun,reviewViewport} from './fixtures/manualReview.js'

test('切换甲乙项目保留代表分子，旧项目晚到的响应不能覆盖当前页', async ({page}, info)=>{
  await reviewViewport(page, info)
  const button=name=>page.getByRole('button',{name,exact:true})
  const workspace=async id=>(await page.request.get('/api/projects/'+id+'/workspace')).json()
  const suffix=String(info.repeatEachIndex+1)
  const nameA='甲 · 两条输入 '+suffix, nameB='乙 · 空项目 '+suffix
  const other=await openProject(page,nameB)
  const project=await createProject(page,nameA)
  await expect(page.getByRole('heading',{name:nameA})).toBeVisible()
  await page.getByLabel('导入清单').setInputFiles({
    name:'pair.csv',mimeType:'text/csv',buffer:Buffer.from('ID,SMILES\nA,CCO\nB,CCN\n'),
  })
  const representative=button('从代表分子开始')
  const selected=button('查看分子 B')
  await expect(representative).toBeEnabled()
  const initial=await workspace(project)
  const picker=button('切换项目')
  const drawer=page.getByRole('dialog',{name:'切换项目'})
  async function switchTo(title) {
    await picker.click()
    await drawer.getByLabel('搜索项目').fill(title)
    await drawer.getByRole('button').filter({hasText:title}).click()
    await expect(page.getByRole('heading',{name:title})).toBeVisible()
  }
  await reviewOrRun(page,info,'project',
    '选「从代表分子开始」和分子 B，打开切换项目抽屉并按 Esc，观察焦点与画布。切到乙，再回到甲并刷新，核对标题、B 的高亮和分子图。',
    async ()=>{
      await representative.click()
      await selected.click()
      await expect.poll(async()=>(await workspace(project)).cursor.line).toBe(3)
      const frame=page.locator('.v2-graph')
      const position=await frame.boundingBox()
      await picker.click()
      await expect(drawer.getByLabel('搜索项目')).toBeFocused()
      expect(await frame.boundingBox()).toEqual(position)
      await page.keyboard.press('Escape')
      await expect(picker).toBeFocused()
      await switchTo(nameB)
      await expect(button('选择文件')).toBeVisible()
      await switchTo(nameA)
      await expect(selected).toHaveAttribute('aria-pressed','true')
      await page.reload()
    })
  await expect(picker).toContainText(nameA)
  await expect(representative).toHaveAttribute('aria-pressed','true')
  await expect(selected).toHaveAttribute('aria-pressed','true')
  const image=page.getByAltText('原始分子 B',{exact:true})
  await expect(image).toBeVisible()
  await image.evaluate(img=>img.decode())
  expect(new URL(await image.getAttribute('src'),page.url()).searchParams.get('smiles')).toBe(initial.batch.records[1].key)
  const restored=await workspace(project)
  expect(restored.batch.id).toBe(initial.batch.id)
  expect(restored.cursor).toMatchObject({mode:'representative',step:'design',line:3})
  await expect(button('在 B 上框选母核')).toBeEnabled()
  await page.screenshot({animations:'disabled',path:info.outputPath('project-restored.png')})

  // Send the first project's valid response after the second one has loaded.
  let hold, release
  const waiting=new Promise(resolve=>{hold=resolve})
  const resume=new Promise(resolve=>{release=resolve})
  const path='**/api/projects/'+project+'/workspace'
  await page.route(path,async route=>{
    const response=await route.fetch()
    hold()
    await resume
    await route.fulfill({response})
  },{times:1})
  const arrived=page.waitForResponse(path)
  try {
    await button('项目管理').click()
    await button('重新读取项目').click()
    await waiting
    await switchTo(nameB)
    await expect(button('选择文件')).toBeVisible()
  } finally {
    release()
  }
  expect((await arrived).ok()).toBeTruthy()
  await expect(picker).toContainText(nameB)
  await expect(selected).toHaveCount(0)
  await expect(button('选择文件')).toBeVisible()
  for (const id of [project,other]) expect((await workspace(id)).project.head_id).toBeNull()
  expect((await workspace(other)).batch).toBeNull()
})

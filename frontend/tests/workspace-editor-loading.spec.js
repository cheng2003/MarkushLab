import {test, expect} from '@playwright/test'
import {beginProvided} from './fixtures/workspace-import.js'

test('编辑器在点击绘制时加载，关闭重开复用模块，画布资源没有缺失', async ({page}, info) => {
  const scripts = []
  const missing = []
  const resources = []
  page.on('response', response => {
    const path = new URL(response.url()).pathname
    if (!path.startsWith('/assets/') && !path.startsWith('/ketcher/')) return
    if (response.status() >= 400) missing.push([path, response.status()])
    resources.push(path)
    if (response.request().resourceType() === 'script') scripts.push(path)
  })
  const {issues, head} = await beginProvided(page, info)
  await page.keyboard.press('Escape')
  const open = page.getByRole('button', {name:'绘制通式', exact:true})
  const editor = page.getByRole('dialog', {name:'新画通式', exact:true})
  await expect(open).toBeEnabled()
  const editorScripts = () => scripts.filter(path => /\/(?:Structure)?Editor-[^/]+\.js$/.test(path))
  expect(editorScripts()).toEqual([])
  expect(resources.filter(path => path.startsWith('/ketcher/'))).toEqual([])

  for (let i = 0; i < 2; i++) {
    await open.click()
    await expect(editor.getByTestId('canvas')).toBeVisible({timeout:35000})
    await expect(editor.getByRole('button', {name:'适应画布', exact:true})).toBeEnabled()
    expect(editorScripts()).toHaveLength(1)
    await page.keyboard.press('Escape')
    await expect(editor).toHaveCount(0)
  }
  expect(missing).toEqual([])
  expect(issues).toEqual([])
  expect(await head()).toBeNull()
  await info.attach('editor-resources', {body:JSON.stringify(resources), contentType:'application/json'})
})

import { expect, test } from '@playwright/test'
import { createProject, login } from './fixtures/project.js'

const button = (page, name) => page.getByRole('button', { name, exact: true })

test('默认登录项目没有任何预览授权步骤或读写请求', async ({ page }, info) => {
  const actions = []
  page.on('request', (request) => {
    if (request.url().endsWith('/preview-permission')) actions.push(request.method())
  })
  await login(page)
  await createProject(page, info.title)
  await button(page, '项目管理').click()
  await expect(button(page, '项目成员')).toBeVisible()
  await expect(button(page, '自动预览')).toHaveCount(0)
  await expect(button(page, '为本项目开启')).toHaveCount(0)
  expect(actions).toEqual([])
})

test('项目管理只在明确确认后开启匿名预览，版本冲突须重新读取', async ({ page }, info) => {
  // Keep regression coverage for installations explicitly using the legacy allowlist.
  await page.route('**/api/login', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), preview_controls: true } })
  })
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  const project = await createProject(page, info.title)
  const dialog = page.getByRole('dialog', { name: '自动预览' })
  const open = async () => {
    await button(page, '项目管理').click()
    await button(page, '自动预览').click()
    await expect(dialog).toBeVisible()
  }
  const exit = async () => {
    await button(dialog, '返回').click()
    await expect(dialog).toHaveCount(0)
  }

  // Real local service, no model or permission changes.
  await open()
  await expect(dialog).toContainText('仅本机核对')
  if (process.env.MARKUSH_LOCAL_ONLY === '1') {
    await expect(dialog).toContainText('外部模型当前不可用')
    await expect(button(dialog, '为本项目开启')).toHaveCount(0)
  }
  await exit()

  // Exercise the online controls against an isolated response double.
  let state = { mode: 'off', version: 0, available: true }
  const writes = []
  const session = (await page.request.get('/api/me')).headers()['x-markush-preview-session']
  expect(session).toBeTruthy()
  await page.route('**/api/projects/' + project + '/preview-permission', async (route) => {
    const req = route.request()
    expect(req.headers()['x-markush-preview-session']).toBe(session)
    if (req.method() === 'PUT') {
      const body = req.postDataJSON()
      writes.push(body)
      if (body.expected_version !== state.version) {
        return route.fulfill({ status: 409, json: { detail: '设置已变化' } })
      }
      state = { ...state, mode: body.allow_anonymous ? 'project' : 'off', version: state.version + 1 }
    }
    return route.fulfill({ json: state })
  })
  await open()
  await expect(dialog).toContainText('当前和后续批次')
  await expect(button(dialog, '为本项目开启')).toBeVisible()
  await exit()
  expect(writes).toEqual([])
  await open()
  await button(dialog, '为本项目开启').click()
  await expect(dialog).toContainText('本项目已开启')
  await exit()
  state.available = false
  await open()
  await expect(dialog).toContainText('外部模型当前不可用')
  await button(dialog, '关闭自动发送').click()
  await expect(dialog).toContainText('仅本机核对')
  await exit()
  state.available = true
  await open()
  await expect(button(dialog, '为本项目开启')).toBeVisible()
  state.version++
  await button(dialog, '为本项目开启').click()
  await expect(dialog).toContainText('设置已变化')
  await button(dialog, '重新读取').click()
  await expect(dialog).toContainText('仅本机核对')
  await exit()
  expect(writes).toEqual([
    { allow_anonymous: true, expected_version: 0 },
    { allow_anonymous: false, expected_version: 1 },
    { allow_anonymous: true, expected_version: 2 },
  ])
  expect(errors).toEqual([])
})

test('自动预览只随本次绘图报告传递项目许可版本', async ({ page }, info) => {
  const { beginProvided, recognizeFormula } = await import('./fixtures/workspace-import.js')
  const csv = 'ID,SMILES\nA,CCOc1cc(F)c(Cl)cc1\nB,CCOc1nc(F)c(Br)cc1\n'
  const { head } = await beginProvided(page, info, csv)
  const grant = 'a'.repeat(64)
  await page.route('**/drawing/assist', async (route) => {
    const response = await route.fetch()
    expect(response.ok()).toBeTruthy()
    await route.fulfill({
      response,
      json: { ...(await response.json()), preview_ai: true, preview_grant: grant },
    })
  })
  const seen = []
  await page.route('**/drawing/agent', async (route) => {
    const req = route.request()
    seen.push([req.headers()['x-markush-preview-grant'], req.postDataJSON().use_model])
    await route.fulfill({ json: { groups: [], repairs: [], used_model: false, warning: '本机模拟完成' } })
  })
  await recognizeFormula(page, 'CCOc1cc(F)c([*:2])cc1')
  await button(page, '预览匹配结果').click()
  await expect(page.getByText('本机模拟完成', { exact: true })).toBeVisible()
  expect(seen).toEqual([[grant, true]])
  expect(await head()).toBeNull()
})

import { test, expect } from '@playwright/test'
import { openProject } from './fixtures/project.js'

async function mockMaterials(page, title, unparsed = false) {
  const project = await openProject(page, title)
  const root = '/api/projects/' + project
  const docs = ['A', 'B'].map(id => ({
    id, project_id: project, title: '合成资料' + id, status: 'ready', kind: 'case', pages: 1,
    pages_without_text: unparsed ? [1] : [],
  }))
  await page.route('**' + root, async route => {
    const response = await route.fetch()
    await route.fulfill({response, json: {...await response.json(), documents: docs}})
  })
  await page.route('**' + root + '/evidence?*', route => route.fulfill({json: []}))
  await page.getByRole('button', {name: '项目管理', exact: true}).click()
  await page.getByRole('button', {name: '项目资料', exact: true}).click()
  const pane = page.locator('.materials-grid section.panel').last()
  const open = id => page.locator('.material-list').getByText('合成资料' + id, {exact: true}).click()
  return {root, pane, open}
}

const rows = (id, excerpt = '对照行' + id) => [{
  id: 'row' + id, document_id: id, label: '条款' + id, excerpt,
  kind: 'case', page: 1, section: 'claim', title: '合成资料' + id,
}]

test('切换材料时隔离加载失败、迟到摘录和原件链接', async ({page}, info) => {
  const {root, pane, open} = await mockMaterials(page, '合成材料切换')
  let finishB, finishLateA
  const pendingB = new Promise(resolve => {finishB = resolve})
  const lateA = new Promise(resolve => {finishLateA = resolve})
  let attemptsA = 0, attemptsB = 0
  await page.route('**' + root + '/documents/*/evidence', async route => {
    const id = route.request().url().split('/').at(-2)
    if (id === 'B' && ++attemptsB === 1) {
      await pendingB
      return route.fulfill({status: 503, json: {detail: '合成材料读取中断'}})
    }
    if (id === 'A' && ++attemptsA === 2) await lateA
    return route.fulfill({json: rows(id, id === 'B' && attemptsB === 3 ? '更新的对照行B' : undefined)})
  })
  const original = id => root + '/documents/' + id + '/original'
  const onlyB = async () => {
    await expect(pane.getByRole('heading')).toHaveText('合成资料B')
    await expect(pane.getByRole('link', {name: '打开原件'})).toHaveAttribute('href', original('B'))
    await expect.soft(pane.getByText('对照行A')).toHaveCount(0, {timeout: 1000})
    await expect.soft(pane.locator('a[href^="' + original('A') + '"]')).toHaveCount(0, {timeout: 1000})
  }

  await open('A')
  await expect(pane.getByText('对照行A')).toBeVisible()
  await open('B')
  try {
    await expect.poll(() => attemptsB).toBe(1)
    await onlyB()
    await page.screenshot({path: info.outputPath('loading.png')})
  } finally {
    finishB()
  }
  await expect(pane.getByText('合成材料读取中断')).toBeVisible()
  await onlyB()
  await page.screenshot({path: info.outputPath('failed.png')})
  await pane.getByRole('button', {name: '重试读取'}).click({timeout: 2000})
  await expect(pane.getByText('对照行B')).toBeVisible()
  await expect(pane.getByRole('link', {name: '原件第 1 页'})).toHaveAttribute('href', original('B') + '#page=1')

  await open('A')
  try {
    await expect.poll(() => attemptsA).toBe(2)
    await open('B')
    await expect(pane.getByText('更新的对照行B')).toBeVisible()
    const arrived = page.waitForResponse(response => response.url().endsWith('/documents/A/evidence'))
    finishLateA()
    await (await arrived).finished()
    await onlyB()
    await expect(pane.getByText('更新的对照行B')).toBeVisible()
  } finally {
    finishLateA()
  }
  await page.screenshot({path: info.outputPath('success.png')})
})

test('快速返回材料时等待本次摘录', async ({page}) => {
  const {root, pane, open} = await mockMaterials(page, '合成材料快速回访')
  let finishB, finishA
  const pendingB = new Promise(resolve => {finishB = resolve})
  const pendingA = new Promise(resolve => {finishA = resolve})
  let attemptsA = 0, attemptsB = 0
  await page.route('**' + root + '/documents/*/evidence', async route => {
    const id = route.request().url().split('/').at(-2)
    if (id === 'B') {
      attemptsB++
      await pendingB
    }
    if (id === 'A' && ++attemptsA === 2) {
      await pendingA
      return route.fulfill({json: rows('A', '重新读取的 A')})
    }
    return route.fulfill({json: rows(id)})
  })
  await open('A')
  await expect(pane.getByText('对照行A')).toBeVisible()
  try {
    await open('B')
    await expect.poll(() => attemptsB).toBe(1)
    await open('A')
    await expect.poll(() => attemptsA).toBe(2)
    await expect(pane.getByText('正在读取条款…')).toBeVisible({timeout: 1500})
    await expect(pane.getByText('对照行A')).toHaveCount(0)
  } finally {
    finishA()
    finishB()
  }
  await expect(pane.getByText('重新读取的 A')).toBeVisible()
})

for (const status of [201, 503]) {
  test(`旧补录响应 ${status} 不干扰当前材料表单`, async ({page}) => {
    const {root, pane, open} = await mockMaterials(page, '合成补录切换 ' + status, true)
    let finishA
    const pendingA = new Promise(resolve => {finishA = resolve})
    const posts = []
    await page.route('**' + root + '/documents/*/evidence', async route => {
      const request = route.request()
      const id = request.url().split('/').at(-2)
      if (request.method() === 'GET') return route.fulfill({json: rows(id)})
      posts.push([id, request.postDataJSON().label])
      if (id === 'A') {
        await pendingA
        return route.fulfill({status, json: status === 201 ? {id: 'new-a'} : {detail: 'A 的合成补录失败'}})
      }
      return route.fulfill({status: 201, json: {id: 'new-b'}})
    })
    const dialog = page.getByRole('dialog', {name: '录入原件证据'})
    const supplement = () => pane.getByRole('button', {name: '补录第 1 页'}).click()
    const fill = async id => {
      await dialog.getByLabel('条款、实施例或图号').fill(id + ' 的补录')
      await dialog.getByLabel('摘录或图式说明').fill(id + ' 的说明')
    }
    await open('A')
    await supplement()
    await fill('A')
    await dialog.getByRole('button', {name: '保存证据'}).click()
    try {
      await expect.poll(() => posts.length).toBe(1)
      await page.keyboard.press('Escape')
      await expect(dialog).toBeHidden()
      await open('B')
      await supplement()
      await fill('B')
      const reply = page.waitForResponse(response =>
        response.request().method() === 'POST' && response.url().endsWith('/documents/A/evidence'))
      finishA()
      await (await reply).finished()
      await expect(dialog.getByRole('button', {name: '保存证据'})).toBeEnabled({timeout: 2000})
      await expect(dialog.getByLabel('条款、实施例或图号')).toHaveValue('B 的补录')
      await expect(dialog.getByRole('alert')).toHaveCount(0)
      await dialog.getByRole('button', {name: '保存证据'}).click()
      await expect(dialog).toBeHidden()
      expect(posts).toEqual([['A', 'A 的补录'], ['B', 'B 的补录']])
    } finally {
      finishA()
    }
  })
}

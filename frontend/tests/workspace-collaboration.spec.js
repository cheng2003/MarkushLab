import { test, expect } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { login, waitJob, openApproval, downloadWord, createProject } from './fixtures/project.js'
import { pdf } from './fixtures/pdf.js'

const headers = { 'X-Markush-Request': '1' }
const button = (page, name) => page.getByRole('button', { name, exact: true })
async function post(client, path, data = {}) {
  const result = await client.post(path, { headers, data })
  expect(result.ok(), await result.text()).toBeTruthy()
  return result.json()
}

async function shared(page, role) {
  const title = '合成协作 ' + randomUUID().slice(0, 8)
  const owner = await page.context().browser().newContext({ baseURL: test.info().project.use.baseURL })
  try {
    await post(owner.request, '/api/login', {
      username: 'browser-admin',
      password: process.env.MARKUSH_BROWSER_PASSWORD,
    })
    const { id } = await post(owner.request, '/api/projects', { name: title })
    const root = '/api/projects/' + id
    const grant = await owner.request.put(root + '/members', {
      headers,
      data: { username: 'browser-test', role },
    })
    expect(grant.ok()).toBeTruthy()
    const { batch_id } = await post(owner.request, root + '/demo')
    const read = async () => (await page.request.get(root)).json()
    await login(page)
    const { id: actor } = await (await page.request.get('/api/me')).json()
    const assignments = { 1: ['F[*:1]', 'C[*:2]'], 2: ['F[*:1]', 'CC[*:2]'], 3: ['Cl[*:1]', 'C[*:2]'] }
    const group = { name: '合成通式', core: '[*:1]c1nccc([*:2])c1', assignments }
    const base = await post(page.request, root + '/revisions', {
      stage: 1,
      title: '共同起草',
      batch_id,
      groups: [group],
      write_combination_limits: true,
    })
    await waitJob(page, root, base.job_id)
    await page.reload()
    await button(page, '切换项目').click()
    await page.getByRole('dialog', { name: '切换项目' }).getByText(title, { exact: true }).click()
    await expect(page.getByRole('heading', { name: title })).toBeVisible()
    await expect(button(page, '版本记录')).toBeVisible()
    return { root, read, actor, base: base.revision_id }
  } finally {
    await owner.close()
  }
}

test('旧审核成员没有项目管理权，确认只绑定本版，恢复前核对全组影响与并发', async ({ page }, info) => {
  const { root, read, actor, base } = await shared(page, 'reviewer')
  await button(page, '项目管理').click()
  await expect(button(page, '删除项目')).toHaveCount(0)
  await expect(button(page, '项目成员')).toHaveCount(0)
  await expect(page.locator('.pj-pop')).toContainText('协作成员')
  await page.keyboard.press('Escape')
  await openApproval(page)
  await button(page, '确认本版本').click()
  const confirm = page.getByRole('dialog', { name: '记录人工复核' })
  await expect(confirm).toContainText('系统基础稿')
  await confirm.getByRole('button', { name: /^确认版本$|^确认并进入分层撰写$/ }).click()
  await expect.poll(async () => (await read()).versions[0].reviewed_by).toBe(actor)
  await button(page, '版本记录').click()
  const row = page.locator('[data-version="' + base + '"]')
  await expect(row).toContainText('本人已确认')
  await expect(row).toContainText('账号「browser-test」')
  await expect(row).toContainText('系统基础稿')
  await expect(row).not.toContainText('IP 已确认')
  const version = (await read()).versions[0]
  expect(version.author).toBe(actor)
  await expect(row).toContainText(
    new Date(version.reviewed_at * 1000).toLocaleString('zh-CN', { hour12: false }),
  )
  const copy = await post(page.request, root + '/revisions/' + base + '/editable-copy')
  await waitJob(page, root, copy.job_id)
  await page.reload()
  await row.click()
  await expect(page.getByText('历史稿 · 只读')).toBeVisible()
  await expect(button(page, '确认本版本')).toHaveCount(0)
  await button(page, '按此版恢复为新版本').click()
  const dialog = page.getByRole('dialog', { name: '恢复历史版本' })
  for (const label of ['第 1 版', '第 2 版', '全组', '待确认', 'browser-test'])
    await expect(dialog).toContainText(label)
  await page.screenshot({ path: info.outputPath('restore.png') })
  await button(dialog, '取消').click()
  expect((await read()).project.head_id).toBe(copy.revision_id)
  await button(page, '按此版恢复为新版本').click()
  const url = root + '/revisions/' + base + '/restore?expected_head=' + copy.revision_id
  const race = await post(page.request, url)
  const [stale] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith(url)),
    button(dialog, '确认恢复').click(),
  ])
  expect(stale.status()).toBe(409)
  await expect(dialog.getByRole('alert')).toBeVisible()
  await page.reload()
  await button(page, '版本记录').click()
  await row.click()
  await button(page, '按此版恢复为新版本').click()
  await expect(dialog).toContainText('第 3 版')
  const [receipt] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/restore?expected_head=' + race.revision_id)),
    button(dialog, '确认恢复').click(),
  ])
  expect(receipt.ok()).toBeTruthy()
  const data = await read()
  expect(data.versions).toHaveLength(4)
  expect(data.versions[0]).toMatchObject({
    parent_id: race.revision_id,
    author: actor,
    reviewed_at: null,
    reviewed_by: null,
  })
  expect(data.versions[3]).toMatchObject({ id: base, reviewed_by: actor, reviewed_at: version.reviewed_at })
})

test('协作成员直接从基础稿进入现有技术对照，另存并确认修订稿', async ({ page }, info) => {
  const { root, read, actor } = await shared(page, 'editor')
  const state = await read()
  if (!state.layering_enabled) {
    await button(page, '分层撰写').click()
    await expect(page.getByText(/当前账号未开放分层撰写/)).toBeVisible()
    await expect(button(page, '准备分层范围草稿')).toHaveCount(0)
  }
  await button(page, '现有技术对照').click()
  await expect(button(page, '准备分层范围草稿')).toHaveCount(0)
  await button(page, '前往稿件审核').click()
  await button(page, '确认本版本').click()
  await button(page, '确认并进入现有技术对照').click()
  await expect(page.locator('.prior-workspace')).toBeVisible()
  await button(page, '上传 PDF').click()
  const upload = page.getByRole('dialog', { name: '上传现有技术 PDF' })
  await upload.getByLabel('公开号', { exact: true }).fill('SYN-COLLAB')
  await upload.getByLabel('公开日', { exact: true }).fill('2020-01-01')
  await upload.getByLabel('PDF 文件').setInputFiles({
    name: '合成协作原件.pdf',
    mimeType: 'application/pdf',
    buffer: pdf(['Claim 1. A synthetic structure used only in local testing.']),
  })
  await button(upload, '上传并解析').click()
  const checkbox = page.getByRole('checkbox', { name: /合成协作原件/ })
  await checkbox.check()
  await expect(button(page, '录入结构证据')).toBeVisible()
  await button(page, '开始对照').click()
  await button(page, '查看修订建议').click()
  await button(page, '填写理由并另存').click()
  await page.getByLabel('修订理由', { exact: true }).fill('核对合成原件第 1 页，保留本次试算的组合。')
  await button(page, '保存版本').click()
  await expect(page.getByRole('heading', { name: '已保存的对照结果' })).toBeVisible()
  await expect(page.locator('.prior-workspace')).toContainText('待确认')
  await button(page, '确认本版本').click()
  await page.getByLabel('确认依据', { exact: true }).fill('已对照合成记录第 1 页，文字范围另行核查。')
  await button(page, '确认版本').click()
  await expect(page.locator('.prior-workspace')).toContainText('本人已确认')
  await expect(page.locator('.prior-workspace')).not.toContainText(/IP 已确认|IP 复核记录/)
  const final = await read()
  expect(final.versions.map((v) => v.stage)).toEqual([3, 1])
  expect(final.versions[0]).toMatchObject({ author: actor, reviewed_by: actor })
  await button(page, '核对正文与导出').click()
  const word = await downloadWord(page, page.getByRole('link', { name: '导出修订稿 Word' }))
  await word.saveAs(info.outputPath('collaborator.docx'))
  await page.screenshot({ path: info.outputPath('prior-verified.png') })
  await button(page, '版本记录').click()
  await expect(page.locator('[data-version="' + final.project.head_id + '"]')).toContainText('browser-test')
  if (!state.layering_enabled) await expect(button(page, '审核意见')).toHaveCount(0)
  expect(root).toBe('/api/projects/' + final.project.id)
  const original = final.versions[1]
  const replaced = await post(
    page.request,
    root + '/revisions/' + original.id + '/restore?expected_head=' + final.project.head_id,
  )
  await waitJob(page, root, replaced.job_id)
  await page.reload()
  await page.locator('[data-version="' + final.project.head_id + '"]').click()
  await expect(page.getByText('历史稿 · 只读')).toBeVisible()
  await expect(button(page, '重新对照与修订')).toHaveCount(0)
  await expect(button(page, '确认本版本')).toHaveCount(0)
  await button(page, '恢复为此版本').click()
  await expect(page.getByRole('dialog', { name: '恢复历史版本' })).toContainText('第 3 版')
  await button(page, '确认恢复').click()
  const restored = page.locator('.prior-workspace')
  await expect(restored).toContainText('历史对照依据为第 1 版')
  await expect(restored).toContainText('本次恢复相对第 3 版')
  await expect(restored).toContainText('待确认')
  await expect(restored).not.toContainText('本人已确认')
  await expect(button(page, '确认本版本')).toBeEnabled()
  const current = await read()
  expect(current.versions[0]).toMatchObject({
    restored_from: final.project.head_id,
    prior_before_id: original.id,
    parent_id: replaced.revision_id,
    reviewed_at: null,
  })
  await button(page, '核对正文与导出').click()
  const pending = await downloadWord(page, page.getByRole('link', { name: '导出修订稿 Word' }))
  await pending.saveAs(info.outputPath('restored.docx'))

  // Replace the session in one login. A separate logout would allow an unrelated
  // poll to receive 401 and close this view before we exercise the old link.
  const link = page.getByRole('link', { name: '导出修订稿 Word' })
  const originalHref = await link.getAttribute('href')
  expect(originalHref).toContain(current.project.head_id)
  const signed = await post(page.request, '/api/login', {
    username: 'browser-admin',
    password: process.env.MARKUSH_BROWSER_PASSWORD,
  })
  expect(signed.id).not.toBe(actor)
  const audit = async () => {
    const result = await page.request.get(root + '/audit')
    expect(result.ok()).toBeTruthy()
    return (await result.json()).filter((row) => row.action === 'revision.export')
  }
  const exportsBefore = await audit()
  expect(exportsBefore.some((row) => row.target === current.project.head_id && row.user_id === actor)).toBe(
    true,
  )
  const href = await link.getAttribute('href')
  expect(href).toBe(originalHref)
  const [refused] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith(href), { timeout: 6000 }),
    link.click(),
  ])
  expect(refused.status()).toBe(409)
  expect(refused.request().headers()['x-markush-actor']).toBe(actor)
  await expect(page.getByRole('alert').filter({ hasText: '账号已变化' })).toBeVisible()
  expect(await audit()).toEqual(exportsBefore)
})

test('同一当前稿已由他人确认时，旧恢复弹窗不写入，换批后只读查看', async ({ page, browser }, info) => {
  const { root, read, base } = await shared(page, 'editor')
  const boss = await browser.newContext({ baseURL: info.project.use.baseURL })
  try {
    await post(boss.request, '/api/login', {
      username: 'browser-admin',
      password: process.env.MARKUSH_BROWSER_PASSWORD,
    })
    await post(page.request, root + '/revisions/' + base + '/review')
    const copy = await post(page.request, root + '/revisions/' + base + '/editable-copy')
    await waitJob(page, root, copy.job_id)
    await page.reload()
    await button(page, '版本记录').click()
    await page.locator('[data-version="' + base + '"]').click()
    await button(page, '按此版恢复为新版本').click()
    await post(boss.request, root + '/revisions/' + copy.revision_id + '/review')
    const writes = []
    page.on('request', (r) => {
      if (r.url().includes('/restore?')) writes.push(r.url())
    })
    const dialog = page.getByRole('dialog', { name: '恢复历史版本' })
    await button(dialog, '确认恢复').click()
    await expect(dialog.getByRole('alert')).toContainText('确认状态或正文已变化')
    expect(writes).toEqual([])
    expect((await read()).versions).toHaveLength(2)
    await page.reload()
    await button(page, '版本记录').click()
    const second = page.locator('[data-version="' + copy.revision_id + '"]')
    await expect(second).toContainText('账号「browser-admin」已确认')
    await expect(second).not.toContainText('本人已确认')
    await post(boss.request, root + '/demo')
    await page.reload()
    await button(page, '版本记录').click()
    await expect(second).toContainText('历史批次')
    await second.click()
    await expect(page.getByText('历史稿 · 只读')).toBeVisible()
    await expect(button(page, '按此版恢复为新版本')).toHaveCount(0)
    await expect(button(page, '确认本版本')).toHaveCount(0)
    expect((await read()).project.head_id).toBeNull()
  } finally {
    await boss.close()
  }
})

test('同一浏览器换号后，旧弹窗不能以新账号确认当前稿', async ({ page }, info) => {
  const { root, read, actor, base } = await shared(page, 'editor')
  await openApproval(page)
  await button(page, '确认本版本').click()
  const confirm = page.getByRole('dialog', { name: '记录人工复核' })
  await expect(confirm).toContainText('系统基础稿')
  const other = await page.context().newPage()
  try {
    // Exercise the stale dialog. Logout during polling has its own 401 tests.
    const signed = await post(other.request, '/api/login', {
      username: 'browser-admin',
      password: process.env.MARKUSH_BROWSER_PASSWORD,
    })
    expect(signed.id).not.toBe(actor)
    expect((await (await page.request.get('/api/me')).json()).id).toBe(signed.id)
    await page.bringToFront()
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/revisions/' + base + '/review')),
      confirm.getByRole('button', { name: /^确认版本$|^确认并进入分层撰写$/ }).click(),
    ])
    const version = (await read()).versions[0]
    expect.soft(version).toMatchObject({ id: base, reviewed_by: null, reviewed_at: null })
    expect.soft(response.status()).toBe(409)
    await expect(confirm.getByRole('alert')).toContainText('账号已变化', { timeout: 3000 })
    await page.screenshot({ path: info.outputPath('actor.png') })
    await page.reload()
    await expect(button(page, '账户菜单')).toContainText('browser-admin')
  } finally {
    await other.close()
  }
})

test('连续新建项目后，切换列表保留两个项目的管理标识', async ({ page }) => {
  await login(page)
  const titles = ['合成甲', '合成乙'].map((name) => name + randomUUID().slice(0, 8))
  for (const name of titles) {
    await createProject(page, name)
    await button(page, '项目管理').click()
    await expect(button(page, '项目成员')).toBeVisible()
    await page.keyboard.press('Escape')
  }
  await button(page, '切换项目').click()
  for (const title of titles)
    await expect(page.locator('.pj-directory button').filter({ hasText: title })).toContainText('可管理', {
      timeout: 2000,
    })
})

// The coverage data is real. Only keep the poll active long enough to exercise a real 401.
async function delayCoveragePoll(page, detail, jobId) {
  const poll = detail.split('/revisions/')[0] + '/jobs/' + jobId
  await page.route(
    '**' + detail,
    async (route) => {
      const response = await route.fetch()
      const data = await response.json()
      expect(data.job.id).toBe(jobId)
      data.job.status = 'running'
      await route.fulfill({ response, json: data })
    },
    { times: 1 },
  )
  const gate = Promise.withResolvers()
  await page.route('**' + poll, async (route) => {
    await gate.promise
    await route.continue()
  })
  return { poll, release: gate.resolve }
}

// Hold an already successful, fully read response. The next write, if any, still uses the real server.
async function pauseResponse(page, path, writePath) {
  await page.evaluate(
    ({ path, writePath }) => {
      const send = window.fetch
      window.followUp = []
      window.fetch = async (...args) => {
        const request = send(...args)
        if (window.releaseResponse && args[1]?.method === 'POST' && String(args[0]).includes(writePath))
          window.followUp.push(request.then((r) => r.status))
        const response = await request
        if (response.ok && new URL(response.url).pathname === path && !window.releaseResponse) {
          const body = await response.json()
          response.json = async () => body
          await new Promise((resolve) => {
            window.releaseResponse = resolve
          })
        }
        return response
      }
    },
    { path, writePath },
  )
}

async function releaseResponse(page) {
  return page.evaluate(async () => {
    window.releaseResponse()
    // The response and its JSON are in memory. Let the awaiting handlers finish this microtask queue.
    await new Promise((resolve) => setTimeout(resolve, 0))
    return Promise.all(window.followUp)
  })
}

for (const redo of [false, true]) {
  test((redo ? '重做' : '撤销') + '在核对当前稿时退出，换号后不得继续恢复', async ({ page }) => {
    const { root, read, actor, base } = await shared(page, 'editor')
    await post(page.request, root + '/revisions/' + base + '/review')
    let head = await post(page.request, root + '/revisions/' + base + '/editable-copy')
    await waitJob(page, root, head.job_id)
    if (redo) {
      await page.reload()
      await button(page, '撤销上次方案修改').click()
      const [restore] = await Promise.all([
        page.waitForResponse((r) => r.url().includes('/restore?')),
        button(page, '确认撤销').click(),
      ])
      expect(restore.status()).toBe(202)
      head = await restore.json()
      await waitJob(page, root, head.job_id)
      await expect(button(page, '重做方案修改')).toBeVisible()
      expect((await read()).versions[0]).toMatchObject({
        id: head.revision_id,
        author: actor,
        reviewed_at: null,
      })
    }

    const detail = root + '/revisions/' + head.revision_id
    const { poll, release } = await delayCoveragePoll(page, detail, head.job_id)
    const other = await page.context().newPage()
    try {
      await page.bringToFront()
      await page.reload()
      await button(page, redo ? '重做方案修改' : '撤销上次方案修改').click()
      const confirm = button(page, redo ? '确认重做' : '确认撤销')
      await expect(confirm).toBeEnabled()

      await pauseResponse(page, detail, '/restore?')
      await confirm.click()
      await page.waitForFunction(() => !!window.releaseResponse)
      const unauthorized = page.waitForResponse((r) => r.url().endsWith(poll))
      await post(other.request, '/api/logout')
      release()
      expect((await unauthorized).status()).toBe(401)
      await expect(page.getByLabel('账号', { exact: true })).toBeVisible()
      const credentials = { username: 'browser-admin', password: process.env.MARKUSH_BROWSER_PASSWORD }
      if (redo) {
        await page.getByLabel('账号', { exact: true }).fill(credentials.username)
        await page.getByLabel('密码', { exact: true }).fill(credentials.password)
        await button(page, '登录').click()
        await expect(button(page, '账户菜单')).toContainText(credentials.username)
      } else {
        await post(other.request, '/api/login', credentials)
      }
      expect((await (await page.request.get('/api/me')).json()).id).not.toBe(actor)
      const audit = async () => {
        const response = await page.request.get(root + '/audit')
        expect(response.ok()).toBeTruthy()
        return (await response.json()).filter((row) => row.action.startsWith('revision.restore'))
      }
      const before = await read()
      const records = await audit()
      const writes = await releaseResponse(page)
      const after = await read()
      expect.soft(writes).toEqual([])
      expect.soft(after.project.head_id).toBe(head.revision_id)
      expect.soft(after.versions.map((v) => v.id)).toEqual(before.versions.map((v) => v.id))
      expect(await audit()).toEqual(records)
    } finally {
      release()
      await other.close()
    }
  })
}

test('批量上传期间工作台退出，不得用新账号继续上传下一份', async ({ page }) => {
  const { root, read, actor, base } = await shared(page, 'editor')
  const detail = root + '/revisions/' + base
  const { job } = await (await page.request.get(detail)).json()
  const { poll, release } = await delayCoveragePoll(page, detail, job.id)
  try {
    await page.reload()
    await button(page, '项目管理').click()
    await button(page, '项目资料').click()
    await button(page, '上传 PDF').click()
    const dialog = page.getByRole('dialog', { name: '上传申请材料' })
    await dialog.getByLabel('PDF 文件').setInputFiles(
      [1, 2].map((index) => ({
        name: '合成' + index + '.pdf',
        mimeType: 'application/pdf',
        buffer: pdf(['Claim ' + index + '. A local synthetic file.']),
      })),
    )
    await pauseResponse(page, root + '/documents', root + '/documents')
    await button(dialog, '上传并解析').click()
    await page.waitForFunction(() => !!window.releaseResponse)
    const unauthorized = page.waitForResponse((r) => r.url().endsWith(poll))
    await post(page.request, '/api/logout')
    release()
    expect((await unauthorized).status()).toBe(401)
    await expect(page.getByLabel('账号', { exact: true })).toBeVisible()
    const signed = await post(page.request, '/api/login', {
      username: 'browser-admin',
      password: process.env.MARKUSH_BROWSER_PASSWORD,
    })
    expect(signed.id).not.toBe(actor)
    const documents = async () => (await read()).documents.map((item) => item.id)
    const before = await documents()
    expect(before).toHaveLength(1)
    expect.soft(await releaseResponse(page)).toEqual([])
    expect(await documents()).toEqual(before)
  } finally {
    release()
  }
})

test('确认后的工作台刷新迟到时保留刚打开的版本记录', async ({ page }) => {
  const { root, base, read, actor } = await shared(page, 'reviewer')
  await openApproval(page)
  await button(page, '确认本版本').click()
  const confirm = page.getByRole('dialog', { name: '记录人工复核' })
  const submit = confirm.getByRole('button', { name: /^确认版本$|^确认并进入分层撰写$/ })
  let release, reached
  const paused = new Promise((resolve) => { reached = resolve })
  const resume = new Promise((resolve) => { release = resolve })
  await page.route('**' + root + '/workspace', async (route) => {
    const response = await route.fetch()
    reached()
    await resume
    await route.fulfill({ response })
  }, { times: 1 })
  await submit.click()
  await paused
  const row = page.locator('[data-version="' + base + '"]')
  let refreshed
  try {
    await button(page, '版本记录').click()
    await expect(row).toContainText('本人已确认')
    refreshed = page.waitForResponse((r) => r.url().endsWith(root + '/revisions/' + base) && r.ok())
  } finally {
    release()
  }
  await refreshed
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  await expect(row).toContainText('本人已确认')
  expect((await read()).versions[0].reviewed_by).toBe(actor)
})

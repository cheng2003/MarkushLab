import { test, expect } from '@playwright/test'
import { beginProvided, recognizeFormula } from './fixtures/workspace-import.js'
test.skip(process.env.MARKUSH_LOCAL_ONLY !== '1', 'Isolated workspace only')
const button = (s, name) => s.getByRole('button', { name, exact: typeof name === 'string' })
const click = (s, n) => button(s, n).click()
const modal = (p, n) => p.getByRole('dialog', { name: n })
const region = (p, n) => p.getByRole('region', { name: n })
const nav = (p, n) => click(p.getByRole('navigation', { name: '工作步骤' }), new RegExp(n))
const at = (p, s) =>
  p.waitForResponse((r) => r.url().endsWith('/drawing/' + s) && r.request().method() === 'POST', {
    timeout: 12000,
  })
const headers = { 'X-Markush-Request': '1' }
const sides = 'Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC'.split(' ')
const core = 'Fc1cc([*:1][*:2])ccc1[*:3]'
const all = sides.map((s, i) => String(i + 1).padStart(3, '0'))
const ids = (body) => body.selections.flatMap((s) => s.ids).sort()
const cutN = (item, n) => item.cuts.find((c) => c.segments[0].atoms.length === n)
async function start(p, i, mix = false) {
  const csv = [
    'ID,SMILES',
    ...sides.map((s, j) => all[j] + ',Fc1cc(' + (mix && j >= 6 ? 'CCN' : 'CCO') + ')ccc1' + s),
  ].join('\n')
  const { issues, root, head } = await beginProvided(p, i, csv)
  await recognizeFormula(p, core)
  const panel = region(p, '按完整片段选择'),
    one = region(p, '单独调整分子'),
    dlg = modal(p, /匹配结果预览|自定义通式并批量提取取代基/),
    confirm = modal(p, '批量提取取代基')
  let book, path
  const menu = async (fn) => {
    const waiting = at(p, 'fragment-choices')
    await fn()
    const res = await waiting
    expect(res.ok()).toBeTruthy()
    path = res.url().split('/fragment-choices')[0]
    book = await res.json()
    await expect(panel.getByLabel('查找完整分子编号')).toBeVisible()
  }
  await menu(async () => {
    await click(p, '预览匹配结果')
    await click(p, '全部工具')
  })
  const opt = (id, n) =>
    cutN(
      book.fragments.find((f) => f.rows.some((r) => r.id === id)),
      n,
    ).options_by_id[id][0]
  const search = async (id) => {
    const lookup = panel.getByLabel('查找完整分子编号')
    await lookup.fill(id)
    await lookup.press('Enter')
    await expect(panel.locator('.fc-compare')).toContainText('原分子 ' + id)
    await panel
      .getByAltText('原分子 ' + id)
      .first()
      .evaluate((img) => img.decode())
  }
  const pick = async (n) => {
    await panel
      .locator('.fc-plan')
      .and(button(panel, new RegExp('R1 ' + n + ' 个原子')))
      .click()
    await panel.locator('.fc-apply').click()
  }
  const single = async (id, n, back = true) => {
    await search(id)
    const el = button(panel, '单独调整 ' + id)
    if (!(await el.isVisible())) await panel.locator('.fc-source summary').click()
    await el.click()
    await expect(one).toBeVisible()
    if (n === 'same' || n === 'opposite')
      await one.getByRole('button', { name: /^采用拆分方式 \d+（1 条）$/, pressed: n === 'same' }).click()
    else if (n) await click(one, '采用拆分方式 ' + opt(id, n).slice(1) + '（1 条）')
    else await click(one, '本轮暂缓 ' + id)
    if (back && (await button(one, '返回片段确认').isVisible())) await click(one, '返回片段确认')
  }
  const check = async (fn = () => click(p, /^(保存部分稿…|核验并查看保存影响|检查保存影响)$/)) => {
    const waiting = at(p, 'preview')
    await fn()
    const res = await waiting,
      body = res.request().postDataJSON()
    expect(res.ok()).toBeTruthy()
    await expect(confirm).toBeVisible()
    return { body }
  }
  const save = async () => {
    const waiting = at(p, 'apply')
    await click(
      confirm,
      /^(建待核对稿（\d+ 条）|建稿并核对取代基|保存新版本|创建基础稿并查看正文|确认保存并查看正文|确认保存新版本)$/,
    )
    const res = await waiting,
      r = await res.json()
    expect(res.ok()).toBeTruthy()
    await expect(confirm).toHaveCount(0)
    expect(await head()).toBe(r.revision_id)
    return r.revision_id
  }
  const read = async (rev) => {
    await p.reload()
    expect(await head()).toBe(rev)
    const base = root + '/revisions/' + rev
    const response = await p.request.get(base + '/workspace/variables')
    expect(response.ok(), await response.text()).toBe(true)
    return response.json()
  }
  const edit = async () => {
    await nav(p, '通式设计')
    await click(p, '编辑当前通式')
    await menu(async () => {
      await click(modal(p, '编辑当前通式'), '预览匹配结果')
      await click(p, '全部工具')
    })
    return book
  }
  const position = () => region(p, '批量设置切分位置')
  return {
    head,
    issues,
    panel,
    dlg,
    api: () => path,
    pick,
    search,
    single,
    check,
    save,
    read,
    edit,
    position,
  }
}

for (const redo of [false, true])
  test('未参与片段批选的编号不显示本轮切口 · ' + (redo ? '重做' : '直选'), async ({ page: p }, i) => {
    const { head, panel, pick, single, check, save, read, search, issues } = await start(p, i)
    await single('012', 0)
    await expect(panel.locator('.fc-impact')).toContainText('可用 11 条')
    await pick(2)
    if (redo) await click(panel, '撤销上次片段选择')
    await click(p, '取消暂不采用，恢复已有拆分示例和统一选择')
    if (redo) await click(panel, '重做片段选择')
    await expect(panel).toContainText('已填入 11 条')
    for (const id of ['001', '012']) {
      await search(id)
      const c = panel.locator('.fc-compare')
      const text = await c.innerText()
      if (id === '001') expect.soft(text).toContain('预览切口 · 原图原子 7–6')
      else expect.soft(text).not.toMatch(/原切口|预览切口/)
      expect.soft(await c.locator('.ws-overlay > g').count()).toBe(id === '001' ? 3 : 2)
    }
    const { body } = await check()
    expect(body.fragment_picks[0].ids).toEqual(all.slice(0, 11))
    expect(ids(body)).toEqual(all.slice(0, 11))
    expect(await head()).toBeNull()
    const result = await read(await save())
    const sources = result.fragment_sets.flatMap((it) => it.plans.flatMap((pl) => pl.sources))
    expect(sources.map((s) => s.id).sort()).toEqual(all.slice(0, 11))
    for (const source of sources) expect(source).toMatchObject({ atoms: [[4, 5], [6]], bonds: [5] })
    expect(issues).toEqual([])
  })
test('仅有重做记录时改设置可取消并恢复原切口', async ({ page: p }, i) => {
  const { head, panel, pick, dlg } = await start(p, i)
  await pick(2)
  await click(panel, '撤销上次片段选择')
  await expect(button(panel, '重做片段选择')).toBeEnabled()
  await click(dlg, '拆分设置')
  expect.soft(await dlg.innerText()).toContain('重做记录')
  await dlg.getByLabel('拆分要求（选填）').fill('甲')
  await expect(panel).toHaveCount(0)
  expect(await button(dlg, '撤销修改并恢复选择').count()).toBe(1)
  await click(dlg, '预览匹配结果')
  await click(modal(p, '重新匹配并放弃旧重做记录？'), '返回设置')
  await click(dlg, '关闭')
  const warn = modal(p, '还有未暂存的选择')
  await expect(warn).toContainText('重做记录')
  await click(warn, '继续核对')
  await click(dlg, '撤销修改并恢复选择')
  await click(panel, '重做片段选择')
  await expect(panel).toContainText('已填入 12 条')
  expect(await head()).toBeNull()
})
for (const redo of [false, true])
  test('覆盖前列出两次切口与编号 · ' + (redo ? '重做' : '选择'), async ({ page: p }, i) => {
    const { head, panel, pick, api, check } = await start(p, i)
    const draft = async () => await (await p.request.get(api() + '/draft')).json()
    const select = async (n) => {
      await pick(n)
      if (redo) await click(panel, '撤销上次片段选择')
    }
    await select(1)
    const req = at(p, 'draft')
    await click(p, '暂存并退出')
    expect((await req).ok()).toBeTruthy()
    await expect(panel).toHaveCount(0)
    const old = await draft()
    await p.locator('.ws-continue summary').click()
    await click(p, '恢复上次通式和候选')
    await expect(panel.locator('.fc-whole img')).toBeVisible()
    await select(2)
    await click(p, '暂存并退出')
    const overwrite = modal(p, '覆盖已有暂存？')
    await expect(overwrite).toBeVisible()

    const key = redo ? 'fragment_redo' : 'fragment_picks'
    expect.soft(await overwrite.innerText()).toContain(redo ? '重做记录' : '片段选择')
    await expect(overwrite.locator('p[data-cut]').first()).toHaveAttribute('data-cut',old.draft[key][0].cut)
    expect.soft(await overwrite.innerText()).not.toContain(old.draft[key][0].cut)
    expect.soft(await overwrite.innerText()).toContain('片段键')
    expect.soft(await overwrite.innerText()).toContain(all.join('、'))
    await click(overwrite, '返回选择')
    expect((await draft()).token).toBe(old.token)
    await click(p, '暂存并退出')
    const confirmed = at(p, 'draft')
    await click(overwrite, '确认覆盖并关闭')
    expect((await confirmed).ok()).toBeTruthy()
    await expect(panel).toHaveCount(0)
    const newer = await draft()
    expect(newer.token).not.toBe(old.token)
    expect(newer.draft.job_id).toBe(old.draft.job_id)
    expect(newer.draft[key][0].cut).not.toBe(old.draft[key][0].cut)
    const reject = await p.request.post(api() + '/draft', {
      headers,
      data: { ...old.draft, previous_token: old.token },
    })
    expect(reject.status()).toBe(409)
    expect((await draft()).token).toBe(newer.token)
    if (redo) {
      const bad = await p.request.post(api() + '/draft', {
        headers,
        data: { ...newer.draft, previous_token: newer.token, individual: [['012', '']] },
      })
      expect(bad.ok()).toBeFalsy()
      expect((await draft()).token).toBe(newer.token)
    }
    await p.reload()
    await click(p, /^继续核对暂存的拆分/)
    if (redo) await click(panel, '重做片段选择')
    await expect(panel).toContainText('已填入 12 条')
    const { body } = await check()
    expect(body.fragment_picks).toEqual(newer.draft[key])
    expect(await head()).toBeNull()
  })

for (const mode of ['held', 'locked', 'manual'])
  test('单独调整后批选跳过例外 · ' + mode, async ({ page: p }, i) => {
    const { head, panel, pick, single, check, save, read, edit, api, issues } = await start(p, i)
    await single('012', 1)
    if (mode === 'locked') await p.getByRole('checkbox', { name: '锁定本次选择的 1 条分配结果' }).check()
    await check()
    const before = await save()
    await expect(p.locator('.ws-table')).toBeVisible()
    await edit()
    if (mode !== 'locked') {
      await single('012', 'opposite')
      if (mode === 'held') await single('012', 0)
    }
    if (mode === 'held')
      expect
        .soft(
          await p
            .locator('.drawing-family')
            .allTextContents()
            .then((rows) => rows.join(' ')),
        )
        .toContain('暂缓仅本轮有效')
    if (mode === 'held') {
      const draft = at(p, 'draft')
      await click(p, '暂存并退出')
      const response = await draft
      expect(response.ok()).toBeTruthy()
      expect(response.request().postDataJSON().individual).toContainEqual(['012', ''])
      await expect(panel).toHaveCount(0)
      await p.reload()
      await click(p, /^继续核对暂存的拆分/)
      await expect(panel.locator('.fc-impact')).toContainText('可用 11 条')
      await expect(p.locator('.drawing-totals')).toContainText('暂不采用 1 条')
    }
    await pick(mode === 'manual' ? 1 : 2)
    await expect(panel).toContainText('已填入 11 条')
    await click(panel, '撤销上次片段选择')
    await click(panel, '重做片段选择')
    const { body } = await check()
    const fp = body.fragment_picks[0]
    expect(fp.ids).toEqual(all.slice(0, 11))
    expect(ids(body)).toEqual(mode === 'manual' ? all : all.slice(0, 11))
    expect(await head()).toBe(before)
    if (mode === 'locked' || mode === 'held') {
      const bad = await p.request.post(api() + '/preview', {
        headers,
        data: { ...body, fragment_picks: [{ ...fp, ids: all }] },
      })
      expect(bad.status()).toBe(409)
      expect(await head()).toBe(before)
    }
    const rev = await save()
    const result = await read(rev)
    const sources = result.fragment_sets.flatMap((it) => it.plans.flatMap((pl) => pl.sources))
    const row = sources.find((s) => s.id === '012')
    expect(row.atoms).toEqual(mode === 'manual' ? [[4, 5], [6]] : [[4], [5, 6]])
    expect(row.bonds).toEqual(mode === 'manual' ? [5] : [4])
    expect(!!row.locked).toBe(mode === 'locked')
    expect(sources.find((s) => s.id === '001').atoms[0]).toEqual(mode === 'manual' ? [4] : [4, 5])
    await expect(p.locator('.ws-table')).toBeVisible()
    if (mode === 'locked') {
      for (const [action, confirm, phase] of [
        ['撤销上次方案修改', '确认撤销', 'undo'],
        ['重做方案修改', '确认重做', 'redo'],
      ]) {
        await click(p, action)
        const pending = p.waitForResponse(
          (r) => new URL(r.url()).pathname.endsWith('/restore') && r.request().method() === 'POST',
        )
        await click(p, confirm)
        const res = await pending
        const response = await res.json()
        expect(res.ok()).toBeTruthy()
        await expect(modal(p, /撤销方案修改|重做方案修改/)).toHaveCount(0)
        await expect(p.locator('.ws-checkbar')).toHaveAttribute('data-version', response.revision_id)
        const rr = await read(response.revision_id)
        const src = rr.fragment_sets.flatMap((it) => it.plans.flatMap((pl) => pl.sources))
        expect(src.find((s) => s.id === '012')).toMatchObject({
          locked: true,
          atoms: [[4], [5, 6]],
          bonds: [4],
        })
        expect(src.length).toBe(phase === 'undo' ? 1 : 12)
      }
    }
    if (mode === 'held') {
      const again = await edit()
      expect(again.fragments[0].rows.find((row) => row.id === '012').state).toBe('previous')
      await expect(p.locator('.drawing-totals')).not.toContainText('暂不采用')
      await single('012', 'opposite')
      const changed = await check()
      expect(ids(changed.body)).toContain('012')
      expect(changed.body.lock).toBeFalsy()
    }
    expect(issues).toEqual([])
  })
test('撤销片段后既有位置批选范围不扩大', async ({ page: p }, i) => {
  const { head, position, panel, pick, single, check, search } = await start(p, i, true)
  await single('012', 1)
  await search('001')
  await pick(1)
  await click(panel, '按位置统一选择 · 预览 5 条')
  const { body: first } = await check(() => click(position(), /按两段基团对应/))
  expect(first.position_pick.ids.slice().sort()).toEqual(all.slice(6, 11))
  expect(first.fragment_picks[0].ids).toEqual(all.slice(0, 6))
  await click(p, '返回修改')
  await click(panel, '撤销上次片段选择')
  const redo = button(panel, '重做片段选择')

  expect.soft(await position().innerText()).toContain('007、008、009、010、011')
  const { body: second } = await check()
  expect(second.position_pick.ids.slice().sort()).toEqual(all.slice(6, 11))
  expect(second.fragment_picks).toBeUndefined()
  expect(ids(second)).toEqual(all.slice(6))
  await click(p, '继续选择拆分方式（6 条）')
  await expect(redo).toBeEnabled()
  await redo.click()
  await expect(panel).toContainText('已填入 6 条')
  expect(await head()).toBeNull()
})
test('原位置批选同值重选与异值改选的来源分开说明', async ({ page: p }, i) => {
  const { head, position, check, save, read, edit, single, panel } = await start(p, i)
  await click(panel, '按位置统一选择 · 预览 12 条')
  const { body: first } = await check(() => click(position(), /按两段基团对应/))
  const old = await save()
  await read(old)
  await edit()
  await single('012', 'same')
  await single('001', 'opposite')
  const d = p.locator('.preview-destinations')

  if (!(await d.locator('p').first().isVisible())) await d.locator('summary').click()
  await expect(d.locator('p').last()).toBeVisible()
  expect.soft(await d.locator('p').filter({ hasText: '012' }).innerText()).toContain('同值重选')
  const { body: next } = await check()
  const option = (b, id) => b.selections.find((s) => s.ids.includes(id)).option
  expect.soft(next.manual_ids?.slice().sort()).toEqual(['001', '012'])
  expect(option(first, '012')).toBe(option(next, '012'))
  expect(option(first, '001')).not.toBe(option(next, '001'))
  const rev = await save()
  const review = await read(rev)

  const sources = review.fragment_sets.flatMap((it) => it.plans.flatMap((pl) => pl.sources))
  expect(sources.find((s) => s.id === '012').origin).toBe('按位置批选')
  expect(sources.find((s) => s.id === '001').origin).toBe('人工选择')
  expect(sources.find((s) => s.id === '012').manual_confirmation).toMatchObject({
    revision: rev,
    same_value: true,
    assignment_revision: old,
  })
  expect(sources.find((s) => s.id === '001').manual_confirmation).toMatchObject({
    revision: rev,
    same_value: false,
    assignment_revision: rev,
  })
  expect(sources.find((s) => s.id === '002').manual_confirmation).toBeUndefined()
  const evidence = p.locator('.ws-fragment-evidence').first()
  await evidence.locator('summary').click()
  await expect(evidence.locator('.fe-ids').filter({ hasText: '012' })).toContainText('本版人工确认')
  expect(await head()).not.toBe(old)
})

test('排除和撤回暂停同值与异值手选，暂存恢复后取消例外才确认', async ({ page: p }, i) => {
  const { head, position, check, save, read, edit, single, panel, search, issues } = await start(p, i)
  await click(panel, '按位置统一选择 · 预览 12 条')
  const { body: first } = await check(() => click(position(), /按两段基团对应/))
  const old = await save()
  await read(old)
  await edit()
  await single('001', 'opposite')
  await single('012', 'same', false)
  const one = region(p, '单独调整分子')
  await click(one, '本通式不采用此分子 · 012')
  await click(one, '返回片段确认')
  const withdraw = p.locator('summary').filter({ hasText: '撤回上次的拆分示例' })
  await withdraw.click()
  const undo = p.getByRole('checkbox', { name: '撤回 001' })
  await undo.check()
  const saving = at(p, 'draft')
  await click(p, '暂存并退出')
  const draft = (await saving).request().postDataJSON()
  expect(draft.suspended_manual_ids.sort()).toEqual(['001', '012'])
  expect(draft.manual_ids).toBeUndefined()
  expect(draft.excluded_ids).toEqual(['012'])
  expect(draft.undo_ids).toEqual(['001'])
  await expect(panel).toHaveCount(0)
  await p.reload()
  await click(p, /^继续核对暂存的拆分/)
  await withdraw.click()
  await expect(undo).toBeChecked()
  await undo.uncheck()
  await search('012')
  const adjust = button(panel, '单独调整 012')
  if (!(await adjust.isVisible())) await panel.locator('.fc-source summary').click()
  await adjust.click()
  await click(one, '取消排除 · 012')
  const { body } = await check()
  expect(body.manual_ids.sort()).toEqual(['001', '012'])
  expect(body.suspended_manual_ids).toBeUndefined()
  expect(body.lock).toBe(false)
  const option = (b, id) => b.selections.find((s) => s.ids.includes(id)).option
  expect(option(first, '012')).toBe(option(body, '012'))
  expect(option(first, '001')).not.toBe(option(body, '001'))
  expect(await head()).toBe(old)
  const revision = await save()
  const data = await read(revision)
  const sources = data.fragment_sets.flatMap((it) => it.plans.flatMap((pl) => pl.sources))
  expect(sources.find((s) => s.id === '012')).toMatchObject({
    origin: '按位置批选',
    manual_confirmation: { revision, assignment_revision: old, same_value: true },
  })
  expect(sources.find((s) => s.id === '001')).toMatchObject({
    origin: '人工选择',
    manual_confirmation: { revision, assignment_revision: revision, same_value: false },
  })
  expect(issues).toEqual([])
})
test('跨页更换分子时不沿用不同变量筛选', async ({ page: p }, i) => {
  const { head, pick, check, save } = await start(p, i)
  await pick(2)
  await check()
  const rev = await save()
  const column = p.getByLabel('核对变量', { exact: true }),
    value = p.getByLabel('筛选变量取值', { exact: true })
  await click(p, /^核对 001 R1 /)
  await expect(column).toBeHidden()
  await click(p, '筛选与显示')
  await column.selectOption('0/R2')
  await expect(value).toHaveCount(0)
  await column.selectOption('0/R3')
  await value.selectOption({ index: 1 })
  await expect(p.locator('.ws-table-foot')).toContainText('显示 1 / 12 条输入')
  await nav(p, '通式设计')
  await click(p, '查看分子 002')
  await expect(button(p, '查看分子 002')).toHaveAttribute('aria-pressed', 'true')
  await nav(p, '取代基核对')

  await expect(column).toHaveValue('0/R1')
  await expect(value).toHaveCount(0)
  await expect(p.locator('.ws-table-foot')).toContainText('显示 12 / 12 条输入')
  expect(await head()).toBe(rev)
})
test('预览上位范围示例后重开仍保留未提交段落', async ({ page: p }, i) => {
  const groups = ['F', 'Cl', 'Br', 'N#C', 'C', 'CO', 'Cl', 'Br', 'F', 'C']
  const csv = [
    'ID,SMILES',
    ...groups.map((s, j) => all[j] + ',' + s + 'c1ccc(C(=O)N' + 'C'.repeat(1 + (j % 3)) + ')cc1'),
  ].join('\n')
  const { head } = await beginProvided(p, i, csv)
  await recognizeFormula(p, '[*:1]c1ccc(C(=O)N[*:2])cc1')
  await click(p, '预览匹配结果')
  await click(p, '检查保存影响')
  await click(p, '批量提取取代基并建稿')
  await expect(p.locator('.ws-table')).toBeVisible()
  const before = await head()
  await click(p, '分层撰写')
  await click(p, '准备分层范围草稿')
  const marker = '【未提交核对】'
  const text = p.getByLabel('人工正文', { exact: true }),
    dlg = modal(p, '编辑段落')
  await click(p, '编辑上位定义')
  await text.fill(marker + (await text.inputValue()))
  await click(dlg, '关闭')
  await click(p, '编辑上位定义')
  expect(await text.inputValue()).toContain(marker)
  await click(dlg, '关闭')
  await click(p, '插入上位范围草稿')
  expect.soft(await text.inputValue()).toContain(marker)
  await click(dlg, '关闭')
  await click(p, '编辑上位定义')
  expect(await text.inputValue()).toContain(marker)
  expect(await head()).toBe(before)
})
for (const kind of ['错误会话', '空回执', '中断'])
  test('画布保留未提交内容 · ' + kind, async ({ page: p }, i) => {
    const { head } = await beginProvided(p, i)
    await p.keyboard.press('Escape')
    const editor = modal(p, '新画通式')
    await click(p, '绘制通式')
    await expect(button(editor, '预览匹配结果')).toBeEnabled({ timeout: 35000 })
    await p.route('**/workspace/canvases', (route) => {
      if (route.request().method() !== 'PUT') return route.fallback()
      if (kind === '中断') return route.abort()
      if (kind === '空回执') return route.fulfill({ body: '' })
      const { sequence, mode, expected_head } = route.request().postDataJSON()
      return route.fulfill({ json: { sequence, mode, expected_head, editor: 'other', saved: true } })
    })
    await click(editor, '通过 SMILES 载入结构')
    await editor.getByLabel('结构 SMILES', { exact: true }).fill('[*:1]Oc1ccc(F)cc1')
    await click(editor, '载入画布')
    await expect(editor).toContainText(/这次修改未暂存|已暂存到个人备选/)
    expect(await editor.innerText()).toContain('这次修改未暂存')
    const atoms = editor.getByTestId('atom')
    const count = await atoms.count()
    expect(count).toBeGreaterThan(2)
    await click(editor, '取消')
    const guard = modal(p, '关闭画布？')
    await expect(guard).toContainText('最新修改尚未成功暂存')
    await click(guard, '继续绘制')
    await expect(atoms).toHaveCount(count)
    expect(await head()).toBeNull()
  })
test('片段拒绝无效回执后保留选择，可重新暂存', async ({ page: p }, i) => {
  const { head, panel, pick } = await start(p, i)
  await pick(1)
  for (const response of [{ json: {} }, { body: '' }, { json: { token: 'f'.repeat(32) } }, null]) {
    await p.route('**/drawing/draft', (route) => (response ? route.fulfill(response) : route.abort()), {
      times: 1,
    })
    await click(p, '暂存并退出')
    await expect(button(p, '暂存并退出')).toBeEnabled({ timeout: 3000 })
    await expect(panel).toContainText('已填入 12 条')
  }
  await click(p, '暂存并退出')
  await expect(panel).toHaveCount(0)
  expect(await head()).toBeNull()
})

test('相同取值预览逐号说明人工及批选保护，慢下载可取消并保留选择', async ({ page: p }, i) => {
  const { head, pick, check, save } = await start(p, i)
  await pick(1)
  await check()
  const rev = await save()
  await click(p, /^核对 001 R1 /)
  await click(p, '调整切分位置')
  const dlg = modal(p, /调整切分位置/)
  await click(dlg, '切分位置 1')
  await dlg.getByLabel('同一通式下取值完全相同的分子').check()
  expect.soft(await dlg.innerText()).toContain('批选')
  await click(dlg, '预览调整影响')
  const skipped = dlg.locator('.ws-skipped')
  await expect(skipped).toBeVisible()
  for (const id of all.slice(1)) {
    await expect(skipped.locator('p').filter({ hasText: id + ' · ' })).toHaveText(
      id + ' · 已有人工确认的归属，请单独调整 · 原稿来源为批量应用',
    )
  }
  await expect(skipped.locator('p')).toHaveCount(11)
  await click(dlg, '取消')
  await click(p, '导出具体取代基')
  const exp = modal(p, '导出具体取代基')
  await click(exp, '仅选 R1')
  const started = p.waitForRequest('**/workspace/variables/word')
  let release
  const gate = new Promise((resolve) => {
    release = resolve
  })
  const sent = []
  p.on('download', (file) => sent.push(file.suggestedFilename()))
  await p.route('**/workspace/variables/word', async (route) => {
    await gate
    await route.fulfill({ status: 500, json: { detail: '模拟下载失败' } })
  })
  const download = /下载具体取代基 Word/
  try {
    await click(exp, download)
    await started
    await expect(button(exp, '正在生成…')).toBeVisible()
    expect.soft(await button(exp, '返回核对').isEnabled()).toBe(true)
    await p.keyboard.press('Escape')
    await expect.soft(exp).toHaveCount(0, { timeout: 2000 })
    await click(p, '导出具体取代基')
    await expect(exp).toContainText('待导出 1 个变量')
    const next = p.waitForRequest('**/workspace/variables/word')
    await click(exp, download)
    await next
    await expect(button(exp, '正在生成…')).toBeVisible()
    await click(exp, '返回核对')
    await expect(exp).toHaveCount(0)
  } finally {
    release()
  }
  if (await exp.isVisible()) await click(exp, '返回核对')
  await click(p, '导出具体取代基')
  await expect(exp).toContainText('待导出 1 个变量')
  await click(exp, download)
  await expect(exp).toContainText('模拟下载失败')
  await click(exp, '返回核对')
  await click(p, '导出具体取代基')
  await expect(exp).toContainText('待导出 1 个变量')
  await click(exp, '返回核对')
  expect(sent).toEqual([])
  expect(await head()).toBe(rev)
})

for (const entry of ['绘制通式', '设置可变连接位点', '回画布修改']) {
  test('重做保护覆盖旁路 · ' + entry, async ({ page: p }, i) => {
    const { panel, pick, head, dlg, api } = await start(p, i)
    const requests = []
    p.on('request', (r) => {
      if (r.url() === api() && r.method() === 'POST') requests.push(r.postDataJSON())
    })
    const site = entry === '设置可变连接位点'
    const canvas = modal(p, '绘制整批通式')
    const guard = modal(p, '重新匹配并放弃旧重做记录？')
    const settings = region(p, '设置可变连接位点')
    await pick(2)
    for (const confirm of [false, true]) {
      await click(panel, '撤销上次片段选择')
      if (entry !== '回画布修改') {
        await click(dlg, '拆分设置')
        await dlg.getByLabel('拆分要求（选填）').fill('甲')
        if (site) await dlg.getByLabel('整批通式 SMILES').fill('Fc1cc([*:1])ccc1[*:2]')
      }
      await click(dlg, entry)
      if (site) {
        await settings.locator('.attachment-point:not(.origin)').first().click()
        await click(settings, '按所选位置匹配全部化合物')
      } else {
        await expect(button(canvas, '预览匹配结果')).toBeEnabled({ timeout: 35000 })
        await click(canvas, '预览匹配结果')
      }
      await expect(guard).toBeVisible({ timeout: 4000 })
      expect(requests).toHaveLength(0)
      if (confirm) {
        const done = p.waitForResponse((r) => r.url() === api() && r.request().method() === 'POST')
        await click(guard, '确认重新匹配')
        expect((await done).ok()).toBeTruthy()
        await expect(modal(p, '匹配结果预览')).toBeVisible()
        expect(requests).toHaveLength(1)
        if (site) expect(requests[0].positions.ends[0].targets).toHaveLength(2)
        if (entry !== '回画布修改') {
          expect(requests[0].check_cut_preference).toBe(true)
          await expect(button(panel, '重做片段选择').and(p.locator(':enabled'))).toHaveCount(0)
        }
      } else {
        await click(guard, '返回设置')
        if (site) await click(settings, '取消选位')
        else await click(canvas, '关闭')
        if (entry !== '回画布修改') await click(dlg, '撤销修改并恢复选择')
        await click(panel, '重做片段选择')
        await expect(panel).toContainText('已填入 12 条')
        expect(requests).toHaveLength(0)
      }
      expect(await head()).toBeNull()
    }
  })
}

test('同令牌异常回读不关闭，正常乱序可重试', async ({ page: p }, i) => {
  const { head, panel, pick, single } = await start(p, i)
  await single('012', 1)
  await single('011', 1)
  await pick(1)
  const save = button(p, '暂存并退出')
  const token = 'a'.repeat(32)
  for (const mutate of [
    (draft) => draft.individual.unshift(['011', '错误']),
    (draft) => draft.individual.pop(),
    (draft) => draft.individual[0].push('多余字段'),
    (draft) => draft.fragment_picks[0].ids.fill('001'),
    (draft) => (draft.fragment_redo = false),
    (draft) => (draft.learned_ids = ''),
    (draft) => (draft.suspended_manual_ids = ['012']),
    (draft) => (draft.manual_ids = []),
    null,
  ]) {
    let draft
    await p.route(
      '**/drawing/draft',
      async (route) => {
        if (route.request().method() === 'POST') {
          draft = route.request().postDataJSON()
          delete draft.previous_token
          await route.fulfill({ json: { token } })
        } else {
          if (mutate) mutate(draft)
          else {
            draft.individual.reverse()
            draft.fragment_picks[0].ids.reverse()
          }
          await route.fulfill({ json: { token, draft } })
        }
      },
      { times: 2 },
    )
    const readback = p.waitForResponse(
      (r) => r.url().endsWith('/drawing/draft') && r.request().method() === 'GET',
    )
    await save.click()
    await readback
    if (mutate) {
      await expect(save).toBeEnabled({ timeout: 3000 })
      await expect(p.getByText(/无法核实暂存回执/).first()).toBeVisible()
      await expect(panel).toContainText('已填入 10 条')
    }
  }
  await expect(panel).toHaveCount(0)
  expect(await head()).toBeNull()
})

test('无旧分配的暂缓只限本轮，重开仍能批选且未锁定', async ({ page: p }, i) => {
  const { single, pick, check, save, read, edit, panel, issues } = await start(p, i)
  await single('012', 0)
  await pick(2)
  const { body } = await check()
  expect(ids(body)).toEqual(all.slice(0, 11))
  expect(body.lock).toBeFalsy()
  await read(await save())
  const again = await edit()
  expect(again.fragments[0].rows.find((row) => row.id === '012').state).toBe('available')
  await expect(panel.locator('.fc-impact')).toContainText('可用 1 条')
  await pick(1)
  const changed = await check()
  expect(changed.body.fragment_picks[0].ids).toEqual(['012'])
  const result = await read(await save())
  const rows = result.fragment_sets.flatMap((it) => it.plans.flatMap((pl) => pl.sources))
  expect(rows.find((s) => s.id === '012')).toMatchObject({ atoms: [[4], [5, 6]], locked: false })
  expect(issues).toEqual([])
})

test('只在明确勾选后推广同值手选，暂存保留确认但不代为示范', async ({ page: p }, i) => {
  const { single, check, save, read, edit, panel, issues, head, api, position } = await start(p, i)
  await click(panel, '按位置统一选择 · 预览 12 条')
  const { body } = await check(() => click(position(), /按两段基团对应/))
  const selections = body.selections.filter((s) => s.ids.includes('012')).map((s) => ({ ...s, ids: ['012'] }))
  const preview = await p.request.post(api() + '/preview', {
    headers,
    data: { ...body, selections, position_pick: { ...body.position_pick, ids: ['012'] } },
  })
  expect(preview.ok()).toBeTruthy()
  const applied = await p.request.post(api() + '/apply', {
    headers,
    data: { expected_head: null, preview_id: (await preview.json()).preview_id, confirmed: true },
  })
  expect(applied.ok()).toBeTruthy()
  const previous = (await applied.json()).revision_id
  await read(previous)
  await edit()
  const requests = []
  p.on('request', (r) => {
    if (
      r.url().endsWith('/drawing/learn') ||
      (r.url().endsWith('/drawing/compare') && r.postDataJSON().propagate)
    )
      requests.push(r.postDataJSON())
  })
  const demo = p.getByRole('checkbox', { name: '将 012 作为示范' })
  await expect(demo).toHaveCount(0)
  await single('012', 'same')
  await expect(demo).not.toBeChecked()
  const panelLesson = p.locator('.drawing-lesson')
  await panelLesson.locator('summary').first().click()
  await expect(button(panelLesson, '本机核对')).toBeDisabled()
  expect(requests).toEqual([])
  await demo.check()
  await expect(panelLesson).toContainText('手选示范 · 012')
  const learned = at(p, 'learn')
  await click(panelLesson, '本机核对')
  const response = await learned
  expect(response.request().postDataJSON()).toMatchObject({ manual_ids: ['012'], example_ids: ['012'] })
  expect(response.ok()).toBeTruthy()
  expect((await response.json()).examples).toEqual(['012'])
  await demo.uncheck()
  await expect(panelLesson.locator('.lesson-result')).toHaveCount(0)
  await demo.check()
  const draft = at(p, 'draft')
  await click(p, '暂存并退出')
  expect((await draft).request().postDataJSON().manual_ids).toEqual(['012'])
  await expect(panel).toHaveCount(0)
  await p.reload()
  await click(p, /^继续核对暂存的拆分/)
  await expect(demo).not.toBeChecked()
  expect(await head()).toBe(previous)
  const next = await check()
  expect(next.body.manual_ids).toEqual(['012'])
  const revision = await save()
  const data = await read(revision)
  const row = data.fragment_sets[0].plans[0].sources[0]
  expect(row).toMatchObject({
    id: '012',
    origin: '按位置批选',
    manual_confirmation: { revision, assignment_revision: previous, same_value: true },
  })
  await edit()
  await expect(demo).toHaveCount(0)
  await expect(panelLesson).not.toContainText('手选示范 · 012')
  expect(issues).toEqual([])
})


test('未署来源的旧暂存保留选择，逐号确认前不能保存成示范', async ({ page: p }, i) => {
  const { head, panel, single, check, save, api } = await start(p, i)
  await single('012', 1)
  const pending = at(p, 'draft')
  await click(p, '暂存并退出')
  const saved = await pending
  const { manual_ids, ...legacy } = saved.request().postDataJSON()
  expect(manual_ids).toEqual(['012'])
  await expect(panel).toHaveCount(0)
  const older = await p.request.post(api() + '/draft', {
    headers,
    data: { ...legacy, previous_token: (await saved.json()).token },
  })
  expect(older.ok()).toBeTruthy()
  await p.reload()
  await click(p, /^继续核对暂存的拆分/)
  await expect(panel).toBeVisible()
  const denied = at(p, 'preview')
  await click(p, /^(保存部分稿…|核验并查看保存影响|检查保存影响)$/)
  const res = await denied
  expect(res.request().postDataJSON().manual_ids).toEqual([])
  expect(res.status()).toBe(409)
  await expect(p.getByText(/无法核实以下选择的来源.*012/).first()).toBeVisible()
  expect(await head()).toBeNull()
  await single('012', 'same')
  await expect(p.getByRole('checkbox', { name: '将 012 作为示范' })).not.toBeChecked()
  const next = await check()
  expect(next.body.manual_ids).toEqual(['012'])
  await save()
})

test('撤销片段后整批建议和拆分偏好都不占用待重做编号', async ({ page: p }, i) => {
  const manual = all.slice(0, 2), pending = all.slice(2, 6), positioned = all.slice(6)
  const agent = region(p, '整批处理建议'), coach = region(p, '拆分偏好建议')
  const requests = []
  p.on('request', (r) => {
    if (/\/drawing\/(agent|learn)$/.test(r.url())) requests.push(r.postDataJSON())
  })
  // Narrow real suggestions to an independent group. An untouched check on a
  // group containing 001 or 002 would hide this regression even before undo.
  await p.route('**/drawing/agent', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    const keep = (row) => ({ ...row, ids: row.ids.filter((id) => pending.includes(id)) })
    const groups = data.groups.map(keep).filter((g) => g.ids.length)
    for (const group of groups) {
      for (const option of group.options) option.picks = option.picks.map(keep).filter((pick) => pick.ids.length)
    }
    await route.fulfill({ response, json: { ...data, groups, combined: null } })
  })
  const { head, issues, panel, search, pick, position, check } = await start(p, i, true)
  await expect(agent).toContainText('4 条可按')
  for (const id of manual) {
    await search(id)
    const adjust = button(panel, '单独调整 ' + id)
    if (!(await adjust.isVisible())) await panel.locator('.fc-source summary').click()
    await adjust.click()
    const one = region(p, '单独调整分子')
    await click(one, '采用拆分方式 2（1 条）')
    await click(one, '返回片段确认')
  }
  await expect(button(coach, '确认填入 10 条未选')).toBeVisible()
  await expect(agent).toContainText('4 条可按')
  expect(requests.find((r) => r.coach)).toMatchObject({ example_ids: manual, use_model: false, consent: false })
  await search('003')
  await pick(1)
  await click(panel, '按位置统一选择 · 预览 6 条')
  const { body: first } = await check(() => click(position(), /按两段基团对应/))
  expect(first.position_pick.ids.slice().sort()).toEqual(positioned)
  expect(first.fragment_picks[0].ids).toEqual(pending)
  await click(p, '返回修改')
  const beforeUndo = requests.length
  await click(panel, '撤销上次片段选择')
  const redo = button(panel, '重做片段选择')
  await expect(redo).toBeEnabled()
  await expect(position()).toContainText('本轮位置批选编号 ' + positioned.join('、'))
  await expect(agent).toHaveCount(0)
  await expect(coach).toHaveCount(0)
  const { body: undone } = await check()
  expect(undone.fragment_picks).toBeUndefined()
  expect(ids(undone)).toEqual([...manual, ...positioned])
  await click(p, '继续选择拆分方式（4 条）')
  await expect(redo).toBeEnabled()
  expect(requests).toHaveLength(beforeUndo)
  await redo.click()
  await expect(panel).toContainText('已填入 4 条')
  const { body: restored } = await check()
  expect(restored.fragment_picks).toEqual(first.fragment_picks)
  expect(ids(restored)).toEqual(all)
  for (const body of [first, undone, restored]) {
    expect(body.manual_ids.slice().sort()).toEqual(manual)
    for (const id of manual) expect(body.selections.find((s) => s.ids.includes(id)).option).toBe('O2')
    expect(body.position_pick).toEqual(first.position_pick)
    expect(body.learned_ids || []).toEqual([])
  }
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

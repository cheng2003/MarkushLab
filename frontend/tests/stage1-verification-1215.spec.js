import {openProject,openSystemPaper,openAdvanced,openApproval} from './fixtures/project.js'
import { test, expect } from '@playwright/test'
import { confirmChange, coreEdit, restoreRevision } from './stage1-actions.js'

const HEADERS = { 'X-Markush-Request': '1' }

async function waitCoverageDone(page, project, revisionId) {
  for (let i = 0; i < 60; i++) {
    const resp = await page.request.get(`/api/projects/${project}/revisions/${revisionId}`)
    const data = await resp.json()
    if (data.job?.status === 'done') return data
    await page.waitForTimeout(250)
  }
  throw new Error('Coverage job timed out')
}

test('合成吡啶 2x2 组合矩阵、只读预览取代基组合限制、写入、取消与恢复上一版', async ({ page }) => {
  const project = await openProject(page, '验证6 · 吡啶2x2组合矩阵')
  const root = `/api/projects/${project}`
  const csv = 'id,SMILES\nP1,Cc1ccnc(F)c1\nP2,CCc1ccnc(F)c1\nP3,Cc1ccnc(Cl)c1\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'py2x2.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  expect(up.ok()).toBe(true)
  const { batch_id } = await up.json()
  const revResp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: '吡啶 2x2 初稿',
      groups: [{
        name: '吡啶系列',
        core: '[*:1]c1nccc([*:2])c1',
        assignments: {
          P1: ['F[*:1]', 'C[*:2]'],
          P2: ['F[*:1]', 'CC[*:2]'],
          P3: ['Cl[*:1]', 'C[*:2]'],
        },
      }],
    },
  })
  expect(revResp.ok()).toBe(true)
  const { revision_id: rev1 } = await revResp.json()
  await waitCoverageDone(page, project, rev1)

  await page.reload()
  await openSystemPaper(page)
  const matrix = page.getByRole('region', { name: '成文组合矩阵' })
  await expect(matrix).toHaveCount(0)
  await page.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(matrix).toBeVisible()
  await expect(matrix.getByRole('button', { name: '额外结构', exact: true })).toBeVisible()
  await expect(matrix.getByRole('button', { name: 'P1', exact: true })).toBeVisible()

  // Click P1 cell and verify trace button
  await matrix.getByRole('button', { name: 'P1', exact: true }).click()
  await expect(matrix.getByRole('button', { name: '溯源 P1', exact: true })).toBeVisible()
  await matrix.getByRole('button', { name: '溯源 P1', exact: true }).click()

  // Open readonly combination-limits preview modal and close -> version count MUST NOT change
  const beforeProj = await (await page.request.get(root)).json()
  await matrix.getByRole('button', { name: '预览按已列组合收窄范围', exact: true }).click()
  const limModal = page.getByRole('dialog', { name: '预览取代基组合限制' })
  await expect(limModal).toBeVisible()
  await expect(limModal).toContainText('草稿覆盖分子 3 → 3 / 3')
  const release = page.waitForResponse(r=>r.url().endsWith(root+'/previews/discard'))
  await page.keyboard.press('Escape')
  await expect(limModal).toHaveCount(0)
  const discarded = await release
  expect(discarded.ok()).toBe(true)
  const ticket = discarded.request().postDataJSON()
  const rejected = await page.request.post(root+'/revisions/'+rev1+'/changes/apply', {
    headers: HEADERS, data: {...ticket, choice:'strict', confirmed:true},
  })
  expect(rejected.status()).toBe(409)
  const afterCloseProj = await (await page.request.get(root)).json()
  expect(afterCloseProj.project.head_id).toBe(beforeProj.project.head_id)
  expect(afterCloseProj.versions.length).toBe(beforeProj.versions.length)

  // Save combination limits -> creates verified new revision
  await matrix.getByRole('button', { name: '预览按已列组合收窄范围', exact: true }).click()
  await expect(limModal).toBeVisible()
  await limModal.getByRole('button', { name: '写入限定并生成新版本', exact: true }).click()
  await expect(limModal).toHaveCount(0)

  const draft = page.getByRole('region', { name: '基础权利要求草稿' })
  await expect(draft.getByText(/结构核验通过/)).toBeVisible()
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(matrix.getByText('已启用取代基组合限制', { exact: true })).toBeVisible()
  await expect(matrix.getByRole('button', { name: '未列入限定', exact: true })).toBeVisible()

  // Verify Word download is valid docx
  const wordHref = await draft.getByRole('link', { name: /导出.*Word/ }).getAttribute('href')
  expect(wordHref).toBeTruthy()
  const wResp = await page.request.get(wordHref.replace('chemdraw=true', 'chemdraw=false'))
  expect(wResp.ok()).toBe(true)
  expect((await wResp.body()).slice(0, 2).toString()).toBe('PK')

  // Cancel limits via preview modal -> returns to expanded state
  await draft.getByRole('button', { name: '取消取代基组合限制', exact: true }).click()
  const unlimModal = page.getByRole('dialog', { name: '取消取代基组合限制' })
  await expect(unlimModal).toBeVisible()
  await expect(unlimModal).toContainText('草稿还覆盖了其他结构')
  await unlimModal.getByRole('button', { name: '取消限定并生成新版本', exact: true }).click()
  await expect(unlimModal).toHaveCount(0)
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(matrix.getByRole('button', { name: '额外结构', exact: true })).toBeVisible()

  // Restore previous limited revision via API/UI and verify clean state returns
  const projAfterUnlim = await (await page.request.get(root)).json()
  const limitedRev = projAfterUnlim.versions[1].id
  const restoreResp = await restoreRevision(page, `${root}/revisions/${limitedRev}/restore`, { headers: HEADERS })
  expect(restoreResp.ok()).toBe(true)
  const { revision_id: restoredId } = await restoreResp.json()
  await waitCoverageDone(page, project, restoredId)
  await page.reload()
  await openSystemPaper(page)
  await expect(draft.getByText(/结构核验通过/)).toBeVisible()
})

test('方案预览弹窗只读不改版本，显式采用才切换，关闭刷新不变', async ({ page }) => {
  const project = await openProject(page, '验证5 · 方案只读预览与采用')
  const root = `/api/projects/${project}`
  const csv = 'id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'scheme.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  const { batch_id } = await up.json()
  const recs = (await (await page.request.get(`${root}/batches/${batch_id}`)).json()).records
  const revResp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: '分组初稿',
      groups: recs.map(r => ({ name: r.id, core: r.key, assignments: { [r.id]: [] } })),
    },
  })
  const { revision_id: rev1 } = await revResp.json()
  await waitCoverageDone(page, project, rev1)

  // Trigger programmatic total formula calculation
  const tfResp = await page.request.post(`${root}/revisions/${rev1}/total-formula`, { headers: HEADERS })
  const { job_id: tfJob } = await tfResp.json()
  for (let i = 0; i < 60; i++) {
    const j = await (await page.request.get(`${root}/jobs/${tfJob}`)).json()
    if (j.status === 'done') break
    await page.waitForTimeout(250)
  }

  await page.reload()
  await openSystemPaper(page)
  const beforeState = await (await page.request.get(root)).json()
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  const uniqueCard = page.getByRole('article', { name: '单一通式' })
  await expect(uniqueCard.getByRole('button', { name: '预览单一通式草稿', exact: true })).toBeVisible()

  // Open readonly preview modal, close, reload -> head_id & version count unchanged!
  await uniqueCard.getByRole('button', { name: '预览单一通式草稿', exact: true }).click()
  const modal = page.getByRole('dialog', { name: '单一通式预览' })
  await expect(modal).toBeVisible()
  await expect(modal).toContainText('当前稿保持不变')
  await page.keyboard.press('Escape')
  await expect(modal).toHaveCount(0)
  await page.reload()
  await openSystemPaper(page)
  const afterClose = await (await page.request.get(root)).json()
  expect(afterClose.project.head_id).toBe(beforeState.project.head_id)
  expect(afterClose.versions.length).toBe(beforeState.versions.length)

  // Now explicitly adopt unique scheme
  await expect(page.getByRole('button',{name:'收起通式方案',exact:true})).toHaveAttribute('aria-expanded','true')
  await uniqueCard.getByRole('button', { name: '预览单一通式草稿', exact: true }).click()
  await expect(modal).toBeVisible()
  await modal.getByRole('button', { name: '采用为当前草稿', exact: true }).click()
  await expect(modal).toHaveCount(0)
  await openSystemPaper(page)
  await expect(uniqueCard).toContainText('当前编辑')

  const afterAdopt = await (await page.request.get(root)).json()
  expect(afterAdopt.project.head_id).not.toBe(rev1)
  expect(afterAdopt.versions.length).toBe(beforeState.versions.length + 1)

  // Preview grouped scheme -> close -> head unchanged -> adopt -> back to grouped
  const groupedCard = page.getByRole('article', { name: '分组通式' })
  await groupedCard.getByRole('button', { name: '预览分组通式草稿', exact: true }).click()
  const gModal = page.getByRole('dialog', { name: '分组通式预览' })
  await expect(gModal).toBeVisible()
  await expect(gModal).toContainText('采用后将回到该方案上次保存的版本')
  await page.keyboard.press('Escape')
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(afterAdopt.project.head_id)

  await groupedCard.getByRole('button', { name: '预览分组通式草稿', exact: true }).click()
  await gModal.getByRole('button', { name: '采用为当前草稿', exact: true }).click()
  await expect(gModal).toHaveCount(0)
  await openSystemPaper(page)
  await expect(groupedCard).toContainText('当前编辑')
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(rev1)
})

test('多端点母核更换在追溯面板分开展示原始片段、已识别片段和候选拆分，刷新和恢复有效', async ({ page }) => {
  const project = await openProject(page, '验证4 · 多端点部分证据展示')
  const root = `/api/projects/${project}`
  const csv = [
    'id,SMILES',
    'OK,Fc1ccc(Oc2ccc(F)cc2)cc1',
    'INTER,Fc1ccc(OCCc2ccc(F)cc2)cc1',
    'DISJOINT,Fc1ccc(OCCc2ccc(Cl)cc2)cc1',
  ].join('\n') + '\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'standalone_pe.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  const { batch_id } = await up.json()
  const r1Resp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: '单端初稿',
      groups: [{
        name: 'S',
        core: 'Fc1ccc([*:9])cc1',
        assignments: {
          OK: ['[*:9]Oc1ccc(F)cc1'],
          INTER: ['[*:9]OCCc1ccc(F)cc1'],
          DISJOINT: ['[*:9]OCCc1ccc(Cl)cc1'],
        },
      }],
    },
  })
  const { revision_id: rev1 } = await r1Resp.json()
  await waitCoverageDone(page, project, rev1)

  const editResp = await coreEdit(page, `${root}/revisions/${rev1}/core`, {
    headers: HEADERS,
    data: { group: 'S', replacement: '[*:2]c1ccc([*:1]c2ccc([*:3])cc2)cc1' },
  })
  expect(editResp.ok()).toBe(true)
  const { revision_id: rev2 } = await editResp.json()
  await waitCoverageDone(page, project, rev2)

  await page.reload()
  await openSystemPaper(page)
  // Locate INTER molecule and open assignment trace details
  const picker = page.getByLabel('选择分子', { exact: true })
  await picker.selectOption('INTER')
  const trace = page.locator('details.input-assignment-trace')
  await trace.locator('> summary').click()
  await expect(trace).toContainText('拆分待核对')
  await expect(trace).toContainText('原始完整片段')
  const fragments=await trace.locator('.drawing-term img').evaluateAll(images=>
    images.map(img=>new URL(img.src).searchParams.get('smiles')))
  expect(fragments).toContain('[*:9]OCCc1ccc(F)cc1')
  await expect(trace).not.toContainText('[*:9]OCCc1ccc(F)cc1')
  await expect(trace).toContainText('已识别片段')
  expect(fragments).toContain('F[*:2]')
  await expect(trace).toContainText('候选拆分（尚未采用） · 2 组')

  // Check DISJOINT has no identified fragments ("无") but 2 candidates
  await picker.selectOption('DISJOINT')
  await expect(trace).toContainText('拆分待核对')
  await expect(trace).toContainText('候选拆分（尚未采用） · 2 组')

  // Reload preserves evidence
  await page.reload()
  await openSystemPaper(page)
  await page.getByLabel('选择分子', { exact: true }).selectOption('INTER')
  await page.locator('details.input-assignment-trace > summary').click()
  await expect(page.locator('details.input-assignment-trace')).toContainText('候选拆分（尚未采用） · 2 组')
})

test('局部对称等价分子在浏览器追溯面板展示等价说明与位置高亮按钮', async ({ page }) => {
  const project = await openProject(page, '验证1/2 · 局部对称分支等价高亮')
  const root = `/api/projects/${project}`
  const csv = 'id,SMILES\nSYM137,C[SH](C)(=O)Nc1ccccc1\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'local_sym.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  const { batch_id } = await up.json()
  const rResp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: '局部对称测试',
      groups: [{
        name: 'S',
        core: 'c1ccccc1[*:1][*:2]',
        assignments: { SYM137: ['R1=N([*:1])S(=O)(C)[*:3]', 'R2=C[*:3]'] },
      }],
    },
  })
  const { revision_id } = await rResp.json()
  await waitCoverageDone(page, project, revision_id)

  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region', { name: '基础权利要求草稿' })
  await expect(draft.getByText(/结构核验通过/)).toBeVisible()
  // Quick trace bar shows 位1 / 位2 highlight toggles
  const quickBar = page.locator('.trace-quick-bar')
  await expect(quickBar).toContainText('还原一致')
  const pos1 = quickBar.getByRole('button', { name: '位1', exact: true }).first()
  const pos2 = quickBar.getByRole('button', { name: '位2', exact: true }).first()
  await expect(pos1).toBeVisible()
  await pos1.click()
  await expect(pos1).toHaveClass(/active/)
  await pos2.click()
  await expect(pos2).toHaveClass(/active/)

  // Expanded assignment trace shows local_branch explanation & 位置 1 / 位置 2 buttons
  const trace = page.locator('details.input-assignment-trace')
  await trace.locator('> summary').click()
  await expect(trace).toContainText('对称等价，交换相同支链不改变取值')
  await expect(trace.getByRole('button', { name: '位置 1', exact: true }).first()).toBeVisible()
  await expect(trace.getByRole('button', { name: '位置 2', exact: true }).first()).toBeVisible()
})

test('复杂连接与非观测额外组合不被简化组合矩阵误导', async ({ page }) => {
  const project = await openProject(page, '验证6 · 复杂连接与非观测组合防护')
  const root = `/api/projects/${project}`

  // 1. Complex linked R1-R2 core (two sites but non-terminal/linked) -> MUST NOT show CombinationMatrix
  const csvLinked = 'id,SMILES\nL1,Fc1ccc(OC)cc1\nL2,Fc1ccc(OCC)cc1\nL3,Fc1ccc(SC)cc1\n'
  const up1 = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'linked.csv', mimeType: 'text/csv', buffer: Buffer.from(csvLinked) } },
  })
  const { batch_id: b1 } = await up1.json()
  const r1Resp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id: b1,
      stage: 1,
      title: '相连两位点复杂连接',
      groups: [{
        name: '相连组',
        core: 'Fc1ccc([*:1][*:2])cc1',
        assignments: {
          L1: ['R1=O([*:1])[*:3]', 'R2=C[*:3]'],
          L2: ['R1=O([*:1])[*:3]', 'R2=CC[*:3]'],
          L3: ['R1=S([*:1])[*:3]', 'R2=C[*:3]'],
        },
      }],
    },
  })
  const { revision_id: rev1 } = await r1Resp.json()
  await waitCoverageDone(page, project, rev1)
  await page.reload()
  await openSystemPaper(page)
  await expect(page.getByRole('region', { name: '成文组合矩阵' })).toHaveCount(0)
  const limit = page.getByRole('button', { name: '预览按已列组合收窄范围', exact: true })
  await expect(limit).toHaveCount(0)
  await page.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(page.getByRole('region', { name: '成文组合矩阵' })).toHaveCount(0)
  await limit.click()
  await expect(page.getByRole('dialog', {name:'预览取代基组合限制'})).toContainText('草稿覆盖分子')
  await page.keyboard.press('Escape')

  // 2. Non-observed explicit combination (unobserved extra example outside observed grid) -> MUST NOT show simplified matrix
  const csvPy = 'id,SMILES\nP1,Cc1ccnc(F)c1\nP2,CCc1ccnc(F)c1\nP3,Cc1ccnc(Cl)c1\n'
  const up2 = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'py_explicit.csv', mimeType: 'text/csv', buffer: Buffer.from(csvPy) } },
  })
  const { batch_id: b2 } = await up2.json()
  const r2Resp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id: b2,
      stage: 1,
      title: '显式额外组合',
      groups: [{
        name: '吡啶显式组',
        core: '[*:1]c1nccc([*:2])c1',
        assignments: {
          P1: ['F[*:1]', 'C[*:2]'],
          P2: ['F[*:1]', 'CC[*:2]'],
          P3: ['Cl[*:1]', 'C[*:2]'],
        },
        // Explicit combinations includes an extra unobserved pair (Br, C) -> matrixData must reject simplified matrix!
        combinations: [
          ['F[*:1]', 'C[*:2]'],
          ['F[*:1]', 'CC[*:2]'],
          ['Cl[*:1]', 'C[*:2]'],
          ['Br[*:1]', 'C[*:2]'],
        ],
      }],
    },
  })
  const { revision_id: rev2 } = await r2Resp.json()
  await waitCoverageDone(page, project, rev2)
  await page.reload()
  await openSystemPaper(page)
  await page.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(page.getByRole('region', { name: '成文组合矩阵' })).toHaveCount(0)
})

test('骨架 X 位在编辑画布直接替换原子顶点显示（无 X2O 错位），支持清除/重标与无损保存', async ({ page }) => {
  const project = await openProject(page, '验证8 · 骨架X位画布顶点显示')
  const root = `/api/projects/${project}`
  const csv = 'id,SMILES\nM1,C(#CC)c1c(F)c2cnc(Cl)cc2n(C)c1=O\nM2,C(#CC)c1c(F)c2cnc(Cl)nc2n(C)c1=S\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'x2o_display.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  expect(up.ok()).toBe(true)
  const { batch_id } = await up.json()
  const revResp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: 'X1X2显示验证稿',
      groups: [{
        name: '总通式',
        core: 'C(#C[*:1])c1c([*:2])c2cnc([*:3][*:8][*:9])[cH:1]c2n([*:4])c1=[O:2]',
        x_sites: 2,
        atom_choices: { X1: ['C', 'N'], X2: ['O', 'S'] },
        assignments: { M1: [], M2: [] },
      }],
    },
  })
  expect(revResp.ok()).toBe(true)
  await page.reload()
  await openSystemPaper(page)

  const formulaBtn = page.getByRole('button', { name: '编辑结构 式（I-1）' })
  await expect(formulaBtn).toBeVisible()
  await formulaBtn.click()
  const editor = page.getByRole('dialog', { name: '编辑结构 · 式（I-1）', exact: true })
  const canvas = editor.getByTestId('canvas')
  await expect(canvas).toBeVisible()
  await expect(editor.getByRole('button', { name: '保存并重新核算', exact: true })).toBeEnabled()

  // X1 and X2 must render directly on their atom vertices without separate O / X2O text.
  const x1Atom = canvas.locator('[data-testid="atom"][data-atomLabel="C"]').filter({ hasText: /^X1$/ })
  const x2Atom = canvas.locator('[data-testid="atom"][data-atomLabel="O"]').filter({ hasText: /^X2$/ })
  await expect(x1Atom).toHaveCount(1)
  await expect(x2Atom).toHaveCount(1)
  await expect(canvas.getByText('X1', { exact: true })).toHaveCount(1)
  await expect(canvas.getByText('X2', { exact: true })).toHaveCount(1)
  await expect(canvas.getByText('O', { exact: true })).toHaveCount(0)

  const x2BoxBefore = await x2Atom.boundingBox()
  expect(x2BoxBefore).not.toBeNull()

  // Saving without changes must round-trip identical underlying elements & AAMs.
  await editor.getByRole('button', { name: '保存并重新核算', exact: true }).click()
  await expect(editor.getByRole('alert')).toHaveText('修改前后是同一个结构。')

  // Clearing X2 mark restores O at the exact same vertex position; re-marking restores X2 cleanly.
  await x2Atom.click({ force: true })
  await editor.getByRole('button', { name: '清除 X 标记', exact: true }).click()
  const clearedO = canvas.locator('[data-testid="atom"][data-atomLabel="O"]').filter({ hasText: /^O$/ })
  await expect(clearedO).toHaveCount(1)
  await expect(canvas.getByText('X2', { exact: true })).toHaveCount(0)
  const oBox = await clearedO.boundingBox()
  expect(oBox).not.toBeNull()
  expect(Math.abs((oBox.x + oBox.width / 2) - (x2BoxBefore.x + x2BoxBefore.width / 2))).toBeLessThan(4)
  expect(Math.abs((oBox.y + oBox.height / 2) - (x2BoxBefore.y + x2BoxBefore.height / 2))).toBeLessThan(4)

  await clearedO.click({ force: true })
  await editor.getByRole('button', { name: '标为 X2', exact: true }).click()
  await expect(x2Atom).toHaveCount(1)
  await expect(canvas.getByText('O', { exact: true })).toHaveCount(0)
  await editor.getByRole('button', { name: '保存并重新核算', exact: true }).click()
  await expect(editor.getByRole('alert')).toHaveText('修改前后是同一个结构。')
})

test('多组独立 R 位缺值防堆叠、母核对比弹窗、全部通过绿标与只读历史版本隔离', async ({ page }) => {
  const project = await openProject(page, '验证9 · 多组缺值与只读历史')
  const root = `/api/projects/${project}`
  const csv = [
    'id,SMILES',
    'A1,Fc1ncccc1',
    'A2,Clc1ncccc1',
    'B1,Cc1ccoc1',
    'B2,CCc1ccoc1',
    'C1,Cc1ccsc1',
    'C2,CCc1ccsc1',
  ].join('\n') + '\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'multi_groups.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  expect(up.ok()).toBe(true)
  const { batch_id } = await up.json()

  // Revision 1: all 3 groups pass 100% (6/6), verifying "结构核验通过" with no redundant coverage count in header.
  const rev1Resp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: '三组全通过基线',
      groups: [
        {
          name: '吡啶组',
          core: '[*:1]c1[cH:1]cccc1',
          x_sites: 1,
          atom_choices: { X1: ['C', 'N'] },
          assignments: { A1: ['F[*:1]', 'X1=N'], A2: ['Cl[*:1]', 'X1=N'] },
        },
        {
          name: '呋喃组',
          core: '[*:1]c1ccoc1',
          assignments: { B1: ['C[*:1]'], B2: ['CC[*:1]'] },
        },
        {
          name: '噻吩组',
          core: '[*:1]c1ccsc1',
          assignments: { C1: ['C[*:1]'], C2: ['CC[*:1]'] },
        },
      ],
    },
  })
  expect(rev1Resp.ok()).toBe(true)
  const { revision_id: rev1 } = await rev1Resp.json()
  await waitCoverageDone(page, project, rev1)

  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region', { name: '基础权利要求草稿', exact: true })
  const head = draft.locator('.draft-document-head')
  await expect(head.getByRole('button', { name: /^结构核验通过/ })).toBeVisible()
  await expect(head).not.toContainText('6 / 6')
  await expect(draft.locator('.draft-batch-actions')).toHaveCount(0)

  // Supply manual terms along with the new sites. Inherited rows would auto-fill the missing H.
  const rev2Pending = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      parent_id: rev1,
      stage: 1,
      title: '三组同时缺独立R位',
      groups: [
        {
          name: '吡啶组',
          core: '[*:1]c1[c:1]([*:2])cccc1',
          x_sites: 1,
          atom_choices: { X1: ['C', 'N'] },
          assignments: { A1: ['[*:1]F', 'X1=N'], A2: ['[*:1]Cl', 'X1=N'] },
        },
        {
          name: '呋喃组',
          core: '[*:1]c1c([*:3])coc1',
          assignments: { B1: ['[*:1]C'], B2: ['[*:1]CC'] },
        },
        {
          name: '噻吩组',
          core: '[*:1]c1c([*:4])csc1',
          assignments: { C1: ['[*:1]C'], C2: ['[*:1]CC'] },
        },
      ],
    },
  })
  const rev2Resp = await confirmChange(page, rev2Pending, HEADERS)
  expect(rev2Resp.ok()).toBe(true)
  const { revision_id: rev2 } = await rev2Resp.json()
  await waitCoverageDone(page, project, rev2)

  await page.reload()
  await openSystemPaper(page)
  // Draft header must cap directly shown rows to 2 and collapse remaining 1 behind toggle.
  await expect(draft.locator('.draft-review-row')).toHaveCount(2)
  const moreBtn = draft.getByRole('button', { name: '另有 1 组待处理' })
  await expect(moreBtn).toBeVisible()
  await moreBtn.click()
  await expect(draft.locator('.draft-review-row')).toHaveCount(3)
  await draft.getByRole('button', { name: '收起其余待处理分组' }).click()
  await expect(draft.locator('.draft-review-row')).toHaveCount(2)

  // Bottom section groups all 3 into 3 finding-groups with 0 per-molecule rows rendered by default.
  await expect(page.getByRole('heading', { name: '分子归类与覆盖核对', exact: true })).toBeVisible()
  await expect(page.locator('.finding-group')).toHaveCount(3)
  await expect(page.locator('.finding-row')).toHaveCount(0)

  // Open CoreReview for 吡啶组: verifies X1=N common atom value, parent core comparison, cancel restore.
  const pyGroup = page.locator('.finding-group').filter({ hasText: '吡啶组' })
  await pyGroup.getByRole('button', { name: '核对母核与变量', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '核对母核与变量', exact: true })
  await expect(dialog).toContainText('X1=N')
  await expect(dialog).toContainText('有 2 条在上个版本还原一致')
  await expect(dialog.getByRole('img', { name: '上个版本的母核' })).toBeVisible()
  await dialog.getByRole('button', { name: '恢复上个版本…', exact: true }).click()
  await page.getByRole('dialog', { name: '恢复历史版本' }).getByRole('button', { name: '取消', exact: true }).click()

  // Expand per-molecule details for 吡啶组 -> 2 rows visible.
  await pyGroup.getByRole('button', { name: '逐分子明细' }).click()
  await expect(pyGroup.locator('.finding-row')).toHaveCount(2)

  // Create Revision 3 (clean) so Revision 2 becomes a read-only historical revision with missing sites.
  const rev3Resp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      parent_id: rev2,
      stage: 1,
      title: '恢复后的最新版',
      groups: [
        {
          name: '吡啶组',
          core: '[*:1]c1[cH:1]cccc1',
          x_sites: 1,
          atom_choices: { X1: ['C', 'N'] },
          assignments: { A1: ['F[*:1]', 'X1=N'], A2: ['Cl[*:1]', 'X1=N'] },
        },
        {
          name: '呋喃组',
          core: '[*:1]c1ccoc1',
          assignments: { B1: ['C[*:1]'], B2: ['CC[*:1]'] },
        },
        {
          name: '噻吩组',
          core: '[*:1]c1ccsc1',
          assignments: { C1: ['C[*:1]'], C2: ['CC[*:1]'] },
        },
      ],
    },
  })
  expect(rev3Resp.ok()).toBe(true)
  const { revision_id: rev3 } = await rev3Resp.json()
  await waitCoverageDone(page, project, rev3)

  // Open Revision 2 as a read-only historical revision via 版本记录.
  await page.reload()
  await openSystemPaper(page)
  await page.getByRole('button', { name: '版本记录', exact: true }).click()
  const rev2Row = page.locator('.list-link').filter({ hasText: '三组同时缺独立R位' })
  await expect(rev2Row).toHaveCount(1)
  await rev2Row.click()
  await expect(page.getByText(/历史稿 · 只读/)).toBeVisible()
  // Read-only history hides direct edit/batch-repair buttons while keeping inspectors readable.
  await expect(draft.getByRole('button', { name: '核对母核与变量' })).toHaveCount(0)
  await expect(page.locator('.finding-group').getByRole('button', { name: '核对母核与变量' })).toHaveCount(0)
  await expect(draft.getByRole('button',{name:/核验/})).toHaveAttribute('aria-expanded','true')
  await expect(draft.getByRole('region', { name: '核验详情' })).toBeVisible()
  await draft.getByRole('button', { name: /取代基来源/ }).click()
  await expect(draft.getByRole('region', { name: '取代基来源' })).toBeVisible()
  await draft.getByRole('button', { name: /权利要求覆盖范围/ }).click()
  await expect(draft.getByRole('region', { name: '权利要求覆盖范围' })).toBeVisible()
  await expect(draft.getByRole('button', { name: '预览按已列组合收窄范围' })).toHaveCount(0)
})

test('串联变量统一提供批量处理切分入口，并验证窄屏草稿标题栏不横向溢出', async ({ page }) => {
  const project = await openProject(page, '验证10 · 串联批量切分与窄屏标题')
  const root = `/api/projects/${project}`
  const csv = 'id,SMILES\nS1,Fc1ccc(OCC)cc1\nS2,Fc1ccc(OCCC)cc1\n'
  const up = await page.request.post(`${root}/imports`, {
    headers: HEADERS,
    multipart: { file: { name: 'linked_batch.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  expect(up.ok()).toBe(true)
  const { batch_id } = await up.json()
  const revResp = await page.request.post(`${root}/revisions`, {
    headers: HEADERS,
    data: {
      batch_id,
      stage: 1,
      title: '串联三变量待切分',
      groups: [{
        name: '串联通式',
        core: 'Fc1ccc([*:1][*:2][*:3])cc1',
        assignments: { S1: [], S2: [] },
      }],
    },
  })
  expect(revResp.ok()).toBe(true)
  const { revision_id } = await revResp.json()
  await waitCoverageDone(page, project, revision_id)

  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region', { name: '基础权利要求草稿', exact: true })
  await expect(draft.getByRole('button', { name: '批量处理切分', exact: true })).toBeVisible()
  await expect(page.locator('.finding-group').getByRole('button', { name: '批量处理切分', exact: true })).toBeVisible()
  await expect(page.locator('.finding-row')).toHaveCount(0)

  // Check responsive header widths (1440 / 1200 / 560) have no horizontal overflow and Word button stays right-aligned.
  for (const width of [1440, 1200, 560]) {
    await page.setViewportSize({ width, height: 900 })
    expect(await draft.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  }
  await page.setViewportSize({ width: 1440, height: 960 })

  await draft.getByRole('button', { name: '批量处理切分', exact: true }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
})

test('母核删去桥接位置先对比，返回画布不改稿，确认备选后刷新保持一致', async ({page}, testInfo) => {
  const project = await openProject(page,'桥接迁移预览')
  const root = '/api/projects/'+project
  const upload = await page.request.post(root+'/imports',{headers:HEADERS, multipart:{file:{
    name:'bridge.csv',mimeType:'text/csv',buffer:Buffer.from('id,SMILES\na,CN1CCNCC1\nb,CN1CCOCC1\n'),
  }}})
  const {batch_id} = await upload.json()
  const create = await page.request.post(root+'/revisions',{headers:HEADERS,data:{
    batch_id,stage:1,title:'桥接稿',groups:[{name:'G',core:'CN(CC[*:2])C([*:11])[*:12]',assignments:{
      a:['[*:2]NC[*:11]','[H][*:12]'],b:['[*:2]OC[*:12]','[H][*:11]'],
    }}],
  }})
  const {revision_id} = await create.json()
  await waitCoverageDone(page,project,revision_id)
  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.locator('.draft-formula img').first().click()
  const editor = page.getByRole('dialog',{name:/编辑结构 · 式/})
  const save = editor.getByRole('button',{name:'保存并重新核算'})
  await expect(save).toBeEnabled({timeout:30000})
  await editor.getByRole('button',{name:'通过 SMILES 载入结构'}).click()
  await editor.getByLabel('结构 SMILES').fill('CNCC[*:2]')
  await editor.getByRole('button',{name:'载入画布',exact:true}).click()
  await save.click()
  const decision = page.getByRole('dialog',{name:'核对母核变化'})
  await expect(decision).toContainText('还原一致 2 → 0 / 2')
  await expect(decision).toContainText('还原一致 2 → 2 / 2')
  await expect.poll(()=>decision.locator('img').evaluateAll(images=>images.every(i=>i.naturalWidth>0))).toBeTruthy()
  await decision.screenshot({path:testInfo.outputPath('bridge-preview.png')})
  await decision.getByRole('button',{name:'返回画布'}).click()
  const head = async ()=>(await (await page.request.get(root)).json()).project.head_id
  expect(await head()).toBe(revision_id)
  await save.click()
  await decision.getByRole('button',{name:'确认改图并保存备选'}).click()
  await expect(editor).toHaveCount(0)
  const saved = await head()
  expect(saved).not.toBe(revision_id)
  await page.reload()
  await openSystemPaper(page)
  await expect(draft).toContainText('R13')
  const data = await waitCoverageDone(page,project,saved)
  expect(data.job.result.verified_ids).toEqual(['a','b'])
  expect(data.stage1_draft.text_audit.ok).toBeTruthy()
})

test('比较拆分方式可排除整类，切换方案并在人工确认后保存', async ({page},testInfo)=>{
  const project=await openProject(page,'比较串联变量')
  const root='/api/projects/'+project
  const csv='id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OCCN)cc1\nC,Oc1ccc(OCCN)cc1\n'
  const up=await page.request.post(root+'/imports',{headers:HEADERS,multipart:{file:{
    name:'chain.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
  }}})
  const {batch_id}=await up.json()
  const assignments={A:['R3=O([*:3])[*:1]','R8=NC[*:1]'],B:['R3=O([*:3])[*:1]','R8=NCC[*:1]']}
  assignments.C=assignments.B
  const save=await page.request.post(root+'/revisions',{headers:HEADERS,data:{batch_id,stage:1,title:'串联比较',
    groups:[{name:'G',core:'Oc1ccc([*:3][*:8])cc1',assignments}]}})
  const {revision_id}=await save.json()
  await waitCoverageDone(page,project,revision_id)
  const edited=await coreEdit(page, root+'/revisions/'+revision_id+'/core',
    {headers:HEADERS,data:{group:'G',replacement:'Oc1ccc([*:3][*:8][*:9])cc1'}})
  const head=(await edited.json()).revision_id
  await page.reload()
  await openSystemPaper(page)
  await page.getByRole('region',{name:/基础.*权利要求草稿/}).getByRole('button',{name:'批量处理切分'}).click()
  const dlg=page.getByRole('dialog')
  await dlg.getByText('比较其他拆分方式',{exact:true}).click()
  const compare=dlg.getByRole('button',{name:'本地算法比较'})
  await compare.click()
  const options=dlg.getByRole('region',{name:'拆分方式比较结果'})
  await expect(options.getByRole('button')).toHaveCount(2)
  await expect(options.getByRole('button',{pressed:true})).toHaveCount(0)
  await expect(dlg.locator('.chain-class-preview')).toHaveCount(0)
  const firstPlan=options.getByRole('button',{name:/本机方案 1/})
  await firstPlan.click()
  await expect(firstPlan).toHaveAttribute('aria-pressed','true')
  await dlg.locator('.chain-class-preview summary').first().click()
  await dlg.getByRole('button',{name:'这类留给人工'}).click()
  await compare.click()
  await expect(options).toContainText('没有可比较的常规拆分方式')
  await dlg.getByRole('button',{name:'取消保留 2 条'}).click()
  await compare.click()
  const other=options.getByRole('button',{name:/本机方案 2/})
  await other.click()
  await expect(other).toHaveAttribute('aria-pressed','true')
  await dlg.locator('.chain-class-preview summary').first().click()
  await dlg.locator('.ai-linked-split-box').screenshot({path:testInfo.outputPath('chain-comparison.png')})
  await dlg.getByRole('button',{name:'应用此类 2 条'}).click()
  const getHead=async()=>(await (await page.request.get(root)).json()).project.head_id
  expect(await getHead()).toBe(head)
  await dlg.getByRole('button',{name:'保存并重新核算'}).click()
  await expect(dlg).toHaveCount(0)
  const latest=await waitCoverageDone(page,project,await getHead())
  expect(latest.job.result.verified_ids).toEqual(['A','B','C'])
})

test('旧稿在画布直接重算已保存的图，原版本在确认前不变', async ({page})=>{
  const project=await openProject(page,'重试已有缺省位点')
  const root='/api/projects/'+project
  const csv='id,SMILES\na,Fc1ccncc1\nb,Fc1ccccc1\n'
  const up=await page.request.post(root+'/imports',{headers:HEADERS,multipart:{file:{
    name:'x.csv',mimeType:'text/csv',buffer:Buffer.from(csv),
  }}})
  const {batch_id}=await up.json()
  const group={name:'G',core:'Fc1cc[cH:1]cc1',x_sites:1,atom_choices:{X1:['C','N']},
    assignments:{a:['X1=N'],b:['X1=C']}}
  const revision=async(parent_id,series)=>{
    const response=await page.request.post(root+'/revisions',{headers:HEADERS,data:{
      batch_id,parent_id,stage:1,title:'重算历史',groups:[series],
    }})
    const result=parent_id ? await confirmChange(page,response,HEADERS) : response
    expect(result.ok()).toBe(true)
    const {revision_id}=await result.json()
    await waitCoverageDone(page,project,revision_id)
    return revision_id
  }
  const parent=await revision(null,group)
  const head=await revision(parent,{...group,core:'Fc1cc[c:1]([*:8])cc1',
    assignments:{a:['X1=N'],b:['X1=C','[H][*:8]']}})
  await page.reload()
  await openSystemPaper(page)
  const draft=page.getByRole('region',{name:/基础.*权利要求草稿/})
  await draft.locator('.draft-formula img').first().click()
  const dlg=page.getByRole('dialog',{name:/编辑结构 · 式/})
  await dlg.getByRole('button',{name:'重算已保存的图'}).click()
  const compare=page.getByRole('dialog',{name:'核对母核变化'})
  await expect(compare).toContainText('还原一致 1 → 2 / 2')
  const getHead=async()=>(await (await page.request.get(root)).json()).project.head_id
  expect(await getHead()).toBe(head)
  await compare.getByRole('button',{name:'保存重算结果'}).click()
  await expect(dlg).toHaveCount(0)
  const latest=await waitCoverageDone(page,project,await getHead())
  expect(latest.job.result.verified_ids).toEqual(['a','b'])
  expect(latest.revision.data.groups[0].assignments.a).toContain('[*:8]')
})

async function freshReference(page, name) {
  const project = await openProject(page, name)
  const root = '/api/projects/' + project
  const upload = await page.request.post(root+'/imports', {headers:HEADERS, multipart:{file:{
    name:'reference.csv', mimeType:'text/csv', buffer:Buffer.from('id,SMILES\nA,N#Cc1ccc(F)cc1\nB,N#Cc1ccc(Cl)cc1\n'),
  }}})
  const {batch_id} = await upload.json()
  const created = await page.request.post(root+'/revisions', {headers:HEADERS, data:{
    stage:1, title:name, batch_id, groups:[{name:'G',core:'N#Cc1ccc([*:12])cc1',
      assignments:{A:['F[*:12]'],B:['Cl[*:12]']}}],
  }})
  expect(created.ok()).toBe(true)
  const {revision_id} = await created.json()
  const detail = await waitCoverageDone(page, project, revision_id)
  return {root, path:root+'/revisions/'+revision_id, detail}
}

test('旧版核验不展示对照，实际审核提交时绑定当前页面的核验结果', async ({page})=>{
  const {path,detail} = await freshReference(page,'复评与审核依据')
  const {current} = detail.stage1_assessment
  // Exercise the old-data UI separately from the real review, without altering storage.
  await page.route('**'+path, async route=>{
    const response = await route.fetch()
    const data = await response.json()
    data.revision.reviewed_at = 123456789
    data.stage1_assessment = {reassessed:true,reviewed:null,current,
      original:{version:3,status:'partial',verified:1,result_digest:'legacy',scope_complete:false}}
    await route.fulfill({response,json:data})
  })
  await page.reload()
  await openSystemPaper(page)
  await expect(page.locator('.stat').filter({hasText:'整稿还原'})).toBeVisible({timeout:18000})
  await expect(page.getByRole('region',{name:'核验结果对照'})).toHaveCount(0)
  await page.unroute('**'+path)
  await page.reload()
  await openApproval(page)
  await page.getByRole('button',{name:'确认本版本',exact:true}).click()
  const review = page.waitForResponse(r=>r.url().endsWith(path+'/review'))
  await page.getByRole('button',{name:'确认并进入分层撰写',exact:true}).click()
  const response = await review
  expect(response.ok()).toBe(true)
  expect(response.request().postDataJSON().expected_result_digest).toBe(current.result_digest)
  expect((await (await page.request.get(path)).json()).stage1_assessment.reviewed).toEqual(current)
})

test('另一窗口保存新版本后，旧保存前检查不能覆盖，原表单可继续查看', async ({page})=>{
  const {root,detail} = await freshReference(page,'两窗口同时编辑')
  await page.reload()
  await openApproval(page)
  const full = page.getByRole('button',{name:'编辑通式与组合规则',exact:true})
  await expect(page.getByRole('button',{name:'确认本版本',exact:true})).toBeVisible()
  await openSystemPaper(page)
  await openAdvanced(page)
  await full.click()
  const editor = page.getByRole('dialog',{name:'编辑基础 Markush规则'})
  await editor.getByLabel('核算口径').selectOption('open')
  await editor.getByRole('button',{name:'另存新版本并核验'}).click()
  const impact = page.getByRole('dialog',{name:'核对保存影响'})
  await expect(impact).toContainText('只能部分核算')
  const other = await page.request.post(root+'/revisions',{headers:HEADERS, data:{
    ...detail.revision.data, parent_id:detail.revision.id, title:'另一窗口保存的标题',
  }})
  expect(other.ok()).toBe(true)
  const latest = await other.json()
  const saving = page.waitForResponse(r=>r.url().endsWith('/changes/apply'))
  await impact.getByRole('button',{name:'确认并保存待核对稿'}).click()
  expect((await saving).status()).toBe(409)
  await expect(impact).toBeHidden()
  await expect(editor.getByLabel('核算口径')).toHaveValue('open')
  const state = await (await page.request.get(root)).json()
  expect(state.project.head_id).toBe(latest.revision_id)
  expect(state.versions).toHaveLength(2)
})


test('三乘三独立位点核对全部额外结构并收窄回三组输入', async ({page}) => {
  const project = await openProject(page, '验证 · 三乘三独立位点')
  const root = '/api/projects/'+project
  const csv = 'id,SMILES\nT1,ClCCOC(=O)NC\nT2,BrCCOC(=O)NCC\nT3,ICCOC(=O)NCCC\n'
  const upload = await page.request.post(root+'/imports', {headers:HEADERS, multipart:{file:{
    name:'independent_3x3.csv', mimeType:'text/csv', buffer:Buffer.from(csv),
  }}})
  expect(upload.ok()).toBe(true)
  const {batch_id} = await upload.json()
  const created = await page.request.post(root+'/revisions', {headers:HEADERS, data:{
    batch_id, stage:1, title:'三乘三独立位点',
    groups:[{name:'独立位点', core:'[*:1]CCOC(=O)N[*:2]', assignments:{
      T1:['Cl[*:1]','C[*:2]'],
      T2:['Br[*:1]','CC[*:2]'],
      T3:['I[*:1]','CCC[*:2]'],
    }}],
  }})
  expect(created.ok()).toBe(true)
  const {revision_id} = await created.json()
  const initial = await waitCoverageDone(page, project, revision_id)
  expect(initial.job.result.verified_ids).toEqual(['T1','T2','T3'])
  await page.reload()
  await openSystemPaper(page)
  const draft = page.getByRole('region',{name:'基础权利要求草稿',exact:true})
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  const scope = draft.getByRole('region',{name:'权利要求覆盖范围'})
  await expect(scope).toContainText('还覆盖 6 个输入以外的结构')
  await expect(scope).not.toContainText('已核对 9 / 9 组取值')
  await expect(scope.getByAltText('已列组合之外的结构示例')).toHaveCount(3)
  const matrix = draft.getByRole('region',{name:'成文组合矩阵'})
  await expect(matrix).toBeVisible()
  for (const id of ['T1','T2','T3']) {
    await expect(matrix.getByRole('button',{name:id,exact:true})).toBeVisible()
  }
  const extras = matrix.getByRole('button',{name:'额外结构',exact:true})
  await expect(extras).toHaveCount(6)
  for (let i=0; i<6; i++) {
    await extras.nth(i).click()
    await expect(extras.nth(i)).toHaveAttribute('aria-pressed','true')
    await expect(matrix.locator('.cm-detail').getByAltText('所选组合结构')).toBeVisible()
  }
  await matrix.getByRole('button',{name:'预览按已列组合收窄范围',exact:true}).click()
  const preview = page.getByRole('dialog',{name:'预览取代基组合限制'})
  await expect(preview).toContainText('草稿覆盖分子 3 → 3 / 3')
  await preview.getByRole('button',{name:'写入限定并生成新版本',exact:true}).click()
  await expect(preview).toHaveCount(0)
  const state = await (await page.request.get(root)).json()
  expect(state.project.head_id).not.toBe(revision_id)
  const limited = await waitCoverageDone(page, project, state.project.head_id)
  expect(limited.job.result.verified_ids).toEqual(['T1','T2','T3'])
  await page.reload()
  await openSystemPaper(page)
  await draft.getByRole('button',{name:/^权利要求覆盖范围/}).click()
  await expect(matrix.getByText('已启用取代基组合限制',{exact:true})).toBeVisible()
  await expect(matrix.getByRole('button',{name:'未列入限定',exact:true})).toHaveCount(6)
})

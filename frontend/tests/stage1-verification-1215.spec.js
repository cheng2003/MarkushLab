import { test, expect } from '@playwright/test'

const HEADERS = { 'X-Markush-Request': '1' }

async function openProject(page, name) {
  await page.goto('/')
  await page.getByLabel('账号', { exact: true }).fill('browser-test')
  await page.getByLabel('密码', { exact: true }).fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('button', { name: '新建项目', exact: true }).last().click()
  await page.getByLabel('项目名称', { exact: true }).fill(name)
  await page.getByRole('button', { name: '创建项目', exact: true }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  return await page.getByRole('option', { name, exact: true }).getAttribute('data-project')
}

async function waitCoverageDone(page, project, revisionId) {
  for (let i = 0; i < 60; i++) {
    const resp = await page.request.get(`/api/projects/${project}/revisions/${revisionId}`)
    const data = await resp.json()
    if (data.job?.status === 'done') return data
    await page.waitForTimeout(250)
  }
  throw new Error('Coverage job timed out')
}

test('合成吡啶 2x2 组合矩阵、只读关联限定预览、写入、取消与恢复上一版', async ({ page }) => {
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
  const matrix = page.getByRole('region', { name: '成文组合矩阵' })
  await expect(matrix).toBeVisible()
  await expect(matrix.getByRole('button', { name: '额外结构', exact: true })).toBeVisible()
  await expect(matrix.getByRole('button', { name: 'P1', exact: true })).toBeVisible()

  // Click P1 cell and verify trace button
  await matrix.getByRole('button', { name: 'P1', exact: true }).click()
  await expect(matrix.getByRole('button', { name: '溯源 P1', exact: true })).toBeVisible()
  await matrix.getByRole('button', { name: '溯源 P1', exact: true }).click()

  // Open readonly combination-limits preview modal and close -> version count MUST NOT change
  const beforeProj = await (await page.request.get(root)).json()
  await matrix.getByRole('button', { name: '预览关联限定', exact: true }).click()
  const limModal = page.getByRole('dialog', { name: '关联限定预览' })
  await expect(limModal).toBeVisible()
  await expect(limModal).toContainText('成文覆盖 3 → 3 / 3')
  await page.keyboard.press('Escape')
  await expect(limModal).toHaveCount(0)
  const afterCloseProj = await (await page.request.get(root)).json()
  expect(afterCloseProj.project.head_id).toBe(beforeProj.project.head_id)
  expect(afterCloseProj.versions.length).toBe(beforeProj.versions.length)

  // Save combination limits -> creates verified new revision
  await matrix.getByRole('button', { name: '预览关联限定', exact: true }).click()
  await expect(limModal).toBeVisible()
  await limModal.getByRole('button', { name: '写入限定并生成新版本', exact: true }).click()
  await expect(limModal).toHaveCount(0)

  const draft = page.getByRole('region', { name: '基础权利要求草稿' })
  await expect(draft.getByText(/全部核验通过/)).toBeVisible()
  // Open matrix summary (collapsed when 0 extra_examples)
  await draft.locator('details.matrix-section > summary').click()
  await expect(matrix.getByText('已启用关联限定', { exact: true })).toBeVisible()
  await expect(matrix.getByRole('button', { name: '未列入限定', exact: true })).toBeVisible()

  // Verify Word download is valid docx
  const wordHref = await draft.getByRole('link', { name: /导出.*Word/ }).getAttribute('href')
  expect(wordHref).toBeTruthy()
  const wResp = await page.request.get(wordHref.replace('chemdraw=true', 'chemdraw=false'))
  expect(wResp.ok()).toBe(true)
  expect((await wResp.body()).slice(0, 2).toString()).toBe('PK')

  // Cancel limits via preview modal -> returns to expanded state
  await draft.getByRole('button', { name: '取消关联限定', exact: true }).click()
  const unlimModal = page.getByRole('dialog', { name: '取消关联限定' })
  await expect(unlimModal).toBeVisible()
  await expect(unlimModal).toContainText('成文范围有扩展')
  await unlimModal.getByRole('button', { name: '取消限定并生成新版本', exact: true }).click()
  await expect(unlimModal).toHaveCount(0)
  await expect(matrix.getByRole('button', { name: '额外结构', exact: true })).toBeVisible()

  // Restore previous limited revision via API/UI and verify clean state returns
  const projAfterUnlim = await (await page.request.get(root)).json()
  const limitedRev = projAfterUnlim.versions[1].id
  const restoreResp = await page.request.post(`${root}/revisions/${limitedRev}/restore`, { headers: HEADERS })
  expect(restoreResp.ok()).toBe(true)
  const { revision_id: restoredId } = await restoreResp.json()
  await waitCoverageDone(page, project, restoredId)
  await page.reload()
  await expect(draft.getByText(/全部核验通过/)).toBeVisible()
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
  const beforeState = await (await page.request.get(root)).json()
  const uniqueCard = page.getByRole('article', { name: '唯一通式' })
  await expect(uniqueCard.getByRole('button', { name: '查看唯一通式草稿', exact: true })).toBeVisible()

  // Open readonly preview modal, close, reload -> head_id & version count unchanged!
  await uniqueCard.getByRole('button', { name: '查看唯一通式草稿', exact: true }).click()
  const modal = page.getByRole('dialog', { name: '唯一通式预览' })
  await expect(modal).toBeVisible()
  await expect(modal).toContainText('当前稿保持不变')
  await page.keyboard.press('Escape')
  await expect(modal).toHaveCount(0)
  await page.reload()
  const afterClose = await (await page.request.get(root)).json()
  expect(afterClose.project.head_id).toBe(beforeState.project.head_id)
  expect(afterClose.versions.length).toBe(beforeState.versions.length)

  // Now explicitly adopt unique scheme
  await uniqueCard.getByRole('button', { name: '查看唯一通式草稿', exact: true }).click()
  await expect(modal).toBeVisible()
  await modal.getByRole('button', { name: '采用此方案', exact: true }).click()
  await expect(modal).toHaveCount(0)
  await expect(uniqueCard).toContainText('当前编辑')

  const afterAdopt = await (await page.request.get(root)).json()
  expect(afterAdopt.project.head_id).not.toBe(rev1)
  expect(afterAdopt.versions.length).toBe(beforeState.versions.length + 1)

  // Preview grouped scheme -> close -> head unchanged -> adopt -> back to grouped
  const groupedCard = page.getByRole('article', { name: '分组通式' })
  await groupedCard.getByRole('button', { name: '查看分组通式草稿', exact: true }).click()
  const gModal = page.getByRole('dialog', { name: '分组通式预览' })
  await expect(gModal).toBeVisible()
  await expect(gModal).toContainText('采用后将回到该方案上次保存的版本')
  await page.keyboard.press('Escape')
  expect((await (await page.request.get(root)).json()).project.head_id).toBe(afterAdopt.project.head_id)

  await groupedCard.getByRole('button', { name: '查看分组通式草稿', exact: true }).click()
  await gModal.getByRole('button', { name: '采用此方案', exact: true }).click()
  await expect(gModal).toHaveCount(0)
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

  const editResp = await page.request.post(`${root}/revisions/${rev1}/core`, {
    headers: HEADERS,
    data: { group: 'S', replacement: '[*:2]c1ccc([*:1]c2ccc([*:3])cc2)cc1' },
  })
  expect(editResp.ok()).toBe(true)
  const { revision_id: rev2 } = await editResp.json()
  await waitCoverageDone(page, project, rev2)

  await page.reload()
  // Locate INTER molecule and open assignment trace details
  const picker = page.getByLabel('选择分子', { exact: true })
  await picker.selectOption('INTER')
  const trace = page.locator('details.input-assignment-trace')
  await trace.locator('> summary').click()
  await expect(trace).toContainText('拆分待核对')
  await expect(trace).toContainText('原始完整片段')
  await expect(trace).toContainText('[*:9]OCCc1ccc(F)cc1')
  await expect(trace).toContainText('已识别片段')
  await expect(trace).toContainText('F[*:2]')
  await expect(trace).toContainText('候选拆分（尚未采用） · 2 组')

  // Check DISJOINT has no identified fragments ("无") but 2 candidates
  await picker.selectOption('DISJOINT')
  await expect(trace).toContainText('拆分待核对')
  await expect(trace).toContainText('候选拆分（尚未采用） · 2 组')

  // Reload preserves evidence
  await page.reload()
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
  const draft = page.getByRole('region', { name: '基础权利要求草稿' })
  await expect(draft.getByText(/全部核验通过/)).toBeVisible()
  // Quick trace bar shows 位1 / 位2 highlight toggles
  const quickBar = page.locator('.trace-quick-bar')
  await expect(quickBar).toContainText('回拼一致')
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
  await expect(page.getByRole('region', { name: '成文组合矩阵' })).toHaveCount(0)
  // Still offers top-level 预览关联限定 button because scope has extra example (S-CC)
  await expect(page.getByRole('button', { name: '预览关联限定', exact: true })).toBeVisible()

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

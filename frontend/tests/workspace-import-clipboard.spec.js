import { test, expect } from '@playwright/test'
import { beginProvided } from './fixtures/workspace-import.js'

const btn = (p, name) => p.getByRole('button', { name, exact: true })
const file = (name) => ({ name, mimeType: 'text/plain', buffer: Buffer.from('[*:1]Oc1ccc(F)cc1') })
const select = (p, name) => p.getByLabel('选择通式文件').setInputFiles(file(name))
const close = (p) => btn(p.getByRole('dialog', { name: '载入已有通式' }), '关闭').click()
const rows = 'ID,SMILES\n1,COc1ccc(F)cc1\n2,CCOc1ccc(F)cc1\n'

for (const stage of ['read', 'getType']) {
  test('剪贴板迟到后不得自动保存 · ' + stage, async ({ page }, info) => {
    await page.addInitScript((stage) => {
      const finished = new Promise((resolve) => {
        window.releaseClip = resolve
      })
      const wait = async () => {
        window.clipPending = true
        await finished
      }
      const item = {
        types: ['chemical/x-mdl-molfile'],
        getType: async () => {
          if (stage === 'getType') await wait()
          return new Blob(['late'])
        },
      }
      Object.defineProperty(navigator, 'clipboard', {
        value: {
          read: async () => {
            if (stage === 'read') await wait()
            return [item]
          },
        },
      })
      const send = window.fetch
      window.clipCalls = 0
      window.fetch = (url, opts) => {
        if (String(url).endsWith('/workspace/formulas') && opts?.method === 'POST') window.clipCalls++
        return send(url, opts)
      }
    }, stage)
    await beginProvided(page, info, rows)
    await btn(page, '从剪贴板读取结构对象').click()
    await page.waitForFunction(() => window.clipPending)
    if (stage === 'read') await close(page)
    else {
      await select(page, '新输入.smi')
      await expect(btn(page, '预览匹配结果')).toBeEnabled()
    }
    const count = await page.evaluate(async () => {
      window.releaseClip()
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      return window.clipCalls
    })
    expect(count).toBe(stage === 'read' ? 0 : 1)
    if (stage === 'getType') await expect(btn(page, '预览匹配结果')).toBeEnabled()
  })
}

test('剪贴板对象重试保留粘贴来源', async ({ page }, info) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: {
        read: async () => [
          {
            types: ['chemical/x-mdl-molfile'],
            getType: async () => new Blob(['synthetic']),
          },
        ],
      },
    })
  })
  await beginProvided(page, info, rows)
  const pasted = []
  await page.route('**/workspace/formulas', async (route) => {
    const body = route.request().postDataBuffer().toString()
    pasted.push(body.includes('name="pasted"\r\n\r\ntrue'))
    const raw = await page.request.post('/api/workspace/formula', {
      headers: { 'X-Markush-Request': '1' },
      multipart: { file: file('reference.smi') },
    })
    expect(raw.ok()).toBeTruthy()
    await route.fulfill({ json: { preview: await raw.json(), saved: pasted.length > 1 } })
  })
  await btn(page, '从剪贴板读取结构对象').click()
  await btn(page, '重试保存').click()
  await expect(page.getByText(/已自动保存到本批/)).toBeVisible()
  expect(pasted).toEqual([true, true])
})

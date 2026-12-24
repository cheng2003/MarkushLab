import { defineConfig } from '@playwright/test'
import { randomBytes } from 'node:crypto'
import { fileURLToPath } from 'node:url'

if (process.env.MARKUSH_UI_REVIEW &&
    (process.env.MARKUSH_BROWSER_DATA || process.env.MARKUSH_LOCAL_ONLY !== '1')) {
  throw new Error('交互复核只允许本机离线模式和自动创建的临时项目。')
}

process.env.MARKUSH_BROWSER_PASSWORD ||= randomBytes(24).toString('hex')
const root = fileURLToPath(new URL('../', import.meta.url))
const python = fileURLToPath(new URL('../.venv/Scripts/python.exe', import.meta.url))
const baseURL = 'http://127.0.0.1:'+(process.env.MARKUSH_BROWSER_PORT || '18765')

export default defineConfig({
  testDir: './tests',
  fullyParallel: false,
  workers: 1,
  timeout: 90000,
  expect: { timeout: 15000 },
  use: { baseURL, channel:'msedge', viewport:{width:1440,height:960}, screenshot:'only-on-failure' },
  webServer: { command:'"' + python + '" -m scripts.browser_server', cwd:root, url:baseURL+'/api/health',
    timeout:120000, reuseExistingServer:false, stdout:'pipe', stderr:'pipe', env:{MARKUSH_ENABLE_LAYERING:process.env.MARKUSH_BROWSER_LAYERING||'1'} },
})

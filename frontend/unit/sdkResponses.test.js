import { execFileSync } from 'node:child_process'
import { execPath } from 'node:process'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const harness = fileURLToPath(new URL('./sdkResponseHarness.js', import.meta.url))
for (const mode of ['query', 'standard', 'layout', 'image', 'chain', 'legacy']) {
  test('SDK ' + mode + ' accepts only one valid terminal result per turn', () => {
    execFileSync(execPath, ['--experimental-vm-modules', harness, mode], {
      env: {},
      stdio: 'pipe',
      timeout: 15000,
    })
  })
}

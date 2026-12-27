// Execute the real entry module. Only these in-memory imports are available;
// no SDK process, credentials, file writes or external calls are needed.
import { readFileSync } from 'node:fs'
import { argv } from 'node:process'
import vm from 'node:vm'
import assert from 'node:assert/strict'

const mode = argv[2]
const once = mode === 'query'
const chain = mode === 'chain' || mode === 'legacy'
const entry = once ? 'query.mjs' : 'chain-session.mjs'
const source = readFileSync(new URL('../../integrations/codebuddy-stage1/' + entry, import.meta.url), 'utf8')
const model = 'test-model'
const assistant = { type: 'assistant', message: { model } }
const delta = { type: 'stream_event', event: { type: 'content_block_delta' } }
const ok = {
  type: 'result',
  subtype: 'success',
  is_error: false,
  result: 'first',
  usage: { input_tokens: 4 },
}
const other = { ...ok, result: 'second' }
const fail = { type: 'result', subtype: 'error_during_execution', is_error: true }
const error = { type: 'error', message: 'private diagnostic' }
const valid = [delta, assistant, ok]

async function replay(turns) {
  const outputs = []
  const prompts = []
  let cleaned = false
  let closed = false
  const requests = turns.map((_, i) => ({
    prompt: 'sample ' + i,
    model,
    timeout_ms: 500,
    ...(mode === 'image' ? { images: [{ label: 'fixture', data: 'AA==' }] } : {}),
  }))
  const proc = {
    env: {
      MARKUSH_STAGE1_SDK_MODEL: model,
      MARKUSH_STAGE1_SDK_KEY: 'offline-key',
      ...(mode === 'legacy' ? {} : { MARKUSH_STAGE1_SDK_PROFILE: mode }),
    },
    uptime: () => 1,
    stdout: { write: (line) => outputs.push(JSON.parse(line)) },
    stdin: { destroy() {} },
    exitCode: 0,
  }
  const context = vm.createContext({ process: proc, clearTimeout() {}, setTimeout: () => ({ unref() {} }) })
  function session(options) {
    assert.equal(options.persistSession, false)
    assert.equal(options.tools.length, 0)
    assert.equal(Object.keys(options.mcpServers).length, 0)
    assert.equal(options.strictMcpConfig, true)
    return {
      connect: async () => {},
      getAvailableModes: async () => {},
      close() {
        closed = true
      },
    }
  }
  async function* stream(events) {
    for (const event of events) {
      if (event === 'throw') throw Error('private diagnostic')
      yield event
    }
  }
  const mocks = {
    'node:fs': {
      readFileSync: () => JSON.stringify(requests[0]),
      mkdtempSync: () => '/mock',
      rmSync: () => {
        cleaned = true
      },
    },
    'node:path': { join: () => '/mock' },
    'node:os': { tmpdir: () => '/mock' },
    'node:readline': {
      createInterface: () => ({
        on() {},
        close() {},
        async *[Symbol.asyncIterator]() {
          for (const req of requests) yield JSON.stringify(req)
        },
      }),
    },
    '@tencent-ai/agent-sdk': {
      query: ({ prompt, options }) => ({
        ...session(options),
        async *[Symbol.asyncIterator]() {
          if (typeof prompt === 'string') prompts.push(prompt)
          else for await (const item of prompt) prompts.push(item.message.content[0].text)
          yield* stream(turns[0])
        },
      }),
      unstable_v2_createSession: (options) => ({
        ...session(options),
        send: async (x) => prompts.push(x),
        stream: () => stream(turns[prompts.length - 1]),
      }),
    },
  }
  const mod = new vm.SourceTextModule(source, { context, identifier: entry })
  await mod.link((specifier) => {
    assert.ok(Object.hasOwn(mocks, specifier))
    const obj = mocks[specifier]
    return new vm.SyntheticModule(
      Object.keys(obj),
      function () {
        for (const [k, v] of Object.entries(obj)) this.setExport(k, v)
      },
      { context },
    )
  })
  await mod.evaluate()
  assert.ok(cleaned && (once || closed))
  assert.doesNotMatch(JSON.stringify(outputs), /private diagnostic|offline-key|sample /)
  return { prompts, code: proc.exitCode, replies: outputs.filter((x) => !x.stage) }
}

const streams = {
  'success-error': [...valid, fail],
  'error-success': [assistant, fail, ok],
  'two-successes': [...valid, other],
  duplicate: [...valid, ok],
  'blank-then-success': [assistant, { ...ok, result: ' ' }, ok],
  'error-event': [...valid, error],
  'earlier-error': [error, ...valid],
  'iterator-error': [...valid, 'throw'],
  'late-model-switch': [...valid, { type: 'assistant', message: { model: 'wrong' } }],
  'wrong-model': [{ type: 'assistant', message: { model: 'wrong' } }, ok],
  'missing-model': [ok],
  'no-result': [assistant],
  'error-only': [assistant, fail],
  'errors-on-success': [assistant, { ...ok, errors: ['private diagnostic'] }],
  'late-model': [ok, assistant],
  'missing-then-success': [assistant, { ...ok, result: undefined }, ok],
  'invalid-flag': [assistant, { ...ok, is_error: true }],
  empty: [assistant, { ...ok, result: ' ' }],
}
const bad = []
for (const [id, events] of Object.entries(streams)) {
  const out = await replay([events])
  if (out.code !== 1 || out.replies.length !== 1 || !out.replies[0].error || 'output' in out.replies[0])
    bad.push(id)
}
const success = await replay([valid])
assert.equal(success.code, 0)
assert.deepEqual(success.prompts, ['sample 0'])
assert.deepEqual(
  success.replies.map((x) => x.output),
  ['first'],
)
assert.equal(success.replies[0].usage.input_tokens, 4)
if (chain) {
  const next = [assistant, other]
  const all = await replay([valid, next, valid])
  assert.equal(all.code, 0)
  assert.deepEqual(
    all.replies.map((x) => [x.turn, x.output]),
    [
      [1, 'first'],
      [2, 'second'],
      [3, 'first'],
    ],
  )
  const broken = await replay([valid, [...next, fail], valid])
  if (
    broken.code !== 1 ||
    broken.replies.length !== 2 ||
    broken.replies[0].output !== 'first' ||
    !broken.replies[1].error ||
    'output' in broken.replies[1] ||
    broken.prompts.length !== 2
  )
    bad.push('second-turn-conflict')
}
assert.deepEqual(bad, [], mode + ' incorrectly accepted ' + bad.join(', '))

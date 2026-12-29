import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  coachExamples,
  projectKey,
  parseRule,
  proposePreference,
} from '../src/features/substituents/drawing/coachPreview.js'

const rule = { basis: 'a'.repeat(64), sites: [], groups: [['a'.repeat(64), 'b'.repeat(64)]] }
const examples = ['A', 'B']
const base = {
  job_id: 'new',
  expected_head: null,
  manual_ids: examples,
  selections: [{ family: 'F1', option: 'O1', ids: examples }],
  held_ids: ['C'],
}
const targets = new Set(['D', 'E'])
const local = {
  ids: ['D'],
  picks: [{ family: 'F1', option: 'O1', ids: ['D'] }],
  examples,
  used_model: false,
  scope_complete: true,
  extra_count: 0,
  after: 3,
  remaining: 1,
  conditions: { R1: ['直链亚烷基'] },
  project_rule: rule,
}
const warning = { warning: '示范切口的化学环境不一致或重复出现，请分开示范或单独按文字要求分析。' }
const question = { analysis: { question: { instruction: '按示范分组', count: 1 } } }
const ask = (send, params = {}) =>
  proposePreference({
    base,
    examples,
    targets,
    allowAI: false,
    send,
    signal: new AbortController().signal,
    ...params,
  })

test('自动示范只取本轮独立手选，跳过原稿、历史、批填与非切口，不能拿暂缓充数', () => {
  const ids = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'J', 'K', 'L']
  const trial = {
    result: { cut_ids: ids.slice(0, -1), excluded_ids: ['D'], undoable_ids: ['E'], protected_ids: ['F'] },
    restored: { manual_ids: ['G'], suspended_manual_ids: ['H'] },
  }
  const saved = {
    ...base,
    manual_ids: ids,
    selections: [{ family: 'F1', option: 'O1', ids }],
    learned_ids: ['I'],
    batches: [{ ids: ['J'] }],
    fragment_picks: [{ ids: ['K'] }],
  }
  assert.deepEqual(
    coachExamples(
      trial,
      saved,
      ids.map((id) => [id, 'O1']),
    ),
    examples,
  )
  assert.deepEqual(
    coachExamples(trial, saved, [
      ['A', 'O1'],
      ['A', 'O1'],
      ['B', 'O2'],
    ]),
    ['A'],
  )
})
test('记忆仅为账号项目下的匿名规则，拒绝跨域键、偏好文本和授权字段', () => {
  assert.notEqual(projectKey('u', '/projects/a'), projectKey('v', '/projects/a'))
  assert.notEqual(projectKey('u', '/projects/a'), projectKey('u', '/projects/b'))
  assert.equal(projectKey('', '/projects/b'), null)
  assert.equal(projectKey('u', '/projects/b/batches/id'), null)
  assert.deepEqual(parseRule(JSON.stringify(rule)), rule)
  for (const payload of [
    { ...rule, consent: true },
    { ...rule, groups: [['A']] },
    { ...rule, sites: ['自定义'] },
    'bad',
  ]) {
    assert.equal(parseRule(JSON.stringify(payload)), null)
  }
})
test('本机优先且普通手选不授权模型，重开记忆只复验，不静默改用其他规则', async () => {
  const calls = []
  const send = async (body) => {
    calls.push(body)
    return local
  }
  assert.deepEqual((await ask(send, { allowAI: true })).plan, local)
  assert.equal(calls.length, 1)
  assert.deepEqual(calls[0], {
    ...base,
    example_ids: examples,
    instruction: '',
    use_model: false,
    consent: false,
    coach: true,
  })
  await ask(async (body) => {
    calls.push(body)
    return warning
  })
  assert.equal(calls.length, 2)
  await ask(
    async (body) => {
      calls.push(body)
      return warning
    },
    { saved: rule, examples: [], allowAI: true },
  )
  assert.equal(calls.length, 3)
  assert.equal(calls[2].use_model, false)
  assert.deepEqual(calls[2].project_rule, rule)
})
test('本机回拼或范围失败、超时、未知错误不触发自动送模', async () => {
  for (const warning of [
    '整体回拼或范围检查未通过，本次未填入。请核对已有选择。',
    '核对切口超时，请重试或逐条核对。',
    '无法处理的状态',
  ]) {
    const calls = []
    const answer = await ask(
      async (body) => {
        calls.push(body)
        return { warning }
      },
      { allowAI: true },
    )
    assert.equal(calls.length, 1)
    assert.equal(calls[0].use_model, false)
    assert.equal(answer.message, warning)
    assert.ok(!answer.plan)
  }
})
test('授权后模型只选候选，仍需再走本机核对且每条都要通过', async () => {
  const calls = []
  const replies = [warning, question, local]
  const result = await ask(
    async (body) => {
      calls.push(body)
      return replies.shift()
    },
    { allowAI: true },
  )
  assert.deepEqual(result.plan, local)
  assert.deepEqual(calls[1], {
    ...base,
    example_ids: examples,
    instruction: '归纳示范',
    consent: false,
    use_model: true,
    refine: true,
  })
  assert.equal(calls[2].instruction, '按示范分组')
  assert.equal(calls[2].use_model, false)
  assert.equal(calls[2].consent, false)
  for (const bad of [
    { ...local, examples: ['A'] },
    { ...local, used_model: true },
    { ...local, ids: ['C'] },
    { ...local, picks: [...local.picks, ...local.picks] },
    { ...local, ids: ['D', 'E'] },
  ]) {
    const returns = [warning, question, bad]
    assert.ok(!(await ask(async () => returns.shift(), { allowAI: true })).plan)
  }
})
test('迟到的本机试算不能引发模型访问或覆盖新选择', async () => {
  const controller = new AbortController()
  let calls = 0
  await assert.rejects(
    ask(
      async () => {
        calls++
        controller.abort()
        return warning
      },
      { allowAI: true, signal: controller.signal },
    ),
    { name: 'AbortError' },
  )
  assert.equal(calls, 1)
})

test('范围未完成或会改变原归属时，自动归纳保留手选且不产生填入计划', async () => {
  for (const delta of [{ scope_complete: false }, { ownership_changes: ['C'] }]) {
    for (const useAI of [true, false]) {
      const unsafe = { ...local, ...delta }
      const answers = useAI ? [warning, question, unsafe] : [unsafe]
      const report = await ask(async () => answers.shift(), { allowAI: true })
      assert.equal(report.plan, undefined)
      assert.match(report.message, /范围|归属/)
      assert.equal(answers.length, 0)
    }
  }
})

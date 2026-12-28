import assert from 'node:assert/strict'
import test from 'node:test'

import {
  recoverySelection,
  recoveryScope,
  initialRecoverySelection,
} from '../src/features/substituents/review/recoverySelection.js'

const events = [
  { line: 2, token: 'first' },
  { line: 2, token: 'second' },
  { line: 3, token: 'only' },
]

test('bulk recovery does not decide which drawing to restore for a repeated row', () => {
  const result = recoverySelection(events, events, new Set())
  assert.equal(result.conflicts, 1)
  assert.deepEqual([...result.tokens], ['only'])
})

test('bulk recovery keeps one explicit choice, with no arbitrary fallback on conflict', () => {
  const chosen = recoverySelection(events, events, new Set(['second']))
  assert.deepEqual([...chosen.tokens].sort(), ['only', 'second'])
  const conflict = recoverySelection(events, events, new Set(['first', 'second']))
  assert.deepEqual([...conflict.tokens], ['only'])
  const filtered = recoverySelection(events, [events[1]], new Set())
  assert.equal(filtered.conflicts, 1)
  assert.equal(filtered.tokens.size, 0)
})

test('the original table line is decisive, even when displayed IDs coincide', () => {
  const different = events.slice(1).map((row) => ({ ...row, id: 'duplicate' }))
  const result = recoverySelection(different, different, new Set())
  assert.equal(result.conflicts, 0)
  assert.deepEqual([...result.tokens], ['second', 'only'])
})

test('status and line filters preserve cross-drawing conflicts without affecting explicit clicks', () => {
  const rows = events.map((item, n) => ({
    ...item,
    disposition: n === 1 ? 'undo' : 'excluded',
  }))
  const lines = new Set([2, 3])
  const excluded = recoveryScope(rows, 'excluded', lines)
  assert.deepEqual(
    excluded.map((e) => e.token),
    ['first', 'only'],
  )
  const all = recoverySelection(excluded, excluded, new Set())
  assert.equal(all.conflicts, 1)
  assert.deepEqual([...all.tokens], ['only'])
  const undo = recoveryScope(rows, 'undo', lines)
  assert.equal(undo.length, 1)
  assert.equal(initialRecoverySelection(undo).size, 0)
  assert.equal(recoverySelection(undo, undo, new Set()).tokens.size, 0)
  assert.deepEqual([...initialRecoverySelection([rows[1]])], ['second'])
  const single = recoveryScope(rows, 'excluded', new Set([3]))
  assert.deepEqual([...initialRecoverySelection(single)], ['only'])
})

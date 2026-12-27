import test from 'node:test'
import assert from 'node:assert/strict'
import { currentQuestion } from '../src/features/substituents/drawing/drawingGuide.js'

const active = new Set(['A', 'B', 'C'])
const families = [{ key: 'F', ids: ['A', 'B', 'C', 'held'], options: [{ key: 'O1' }, { key: 'O2' }] }]
const choices = [
  { option: 'O1', count: 1, ids: ['B'] },
  { option: 'O2', count: 2, ids: ['B', 'C'] },
]
const question = { id: 'A', family: 'F', low: 1, high: 2, affected: ['B', 'C'], choices, reason: '核对切口' }
const check = (patch) => currentQuestion({ question: { ...question, ...patch } }, families, active)

test('only show estimates for an unresolved molecule and its current alternatives', () => {
  assert.deepEqual(check({}), question)
  assert.equal(currentQuestion({ question: null }, families, active), null)
  assert.equal(check({ id: 'held' }), null)
  assert.equal(check({ family: 'wrong' }), null)
  assert.equal(check({ affected: ['B', 'held'] }), null)
  assert.equal(check({ choices: [choices[0], { ...choices[1], option: 'wrong' }] }), null)
  assert.equal(check({ choices: [choices[0], { ...choices[1], ids: ['B', 'held'] }] }), null)
})

test('do not count the example itself, double count a molecule or overstate the impact', () => {
  assert.equal(check({ high: 3 }), null)
  assert.equal(check({ low: 2 }), null)
  for (const ids of [['B', 'B'], ['B', 'A'], ['B']]) {
    assert.equal(check({ choices: [choices[0], { ...choices[1], ids }] }), null)
  }
})

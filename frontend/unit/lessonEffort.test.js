import test from 'node:test'
import assert from 'node:assert/strict'
import { lessonProgress } from '../src/features/substituents/drawing/lessonEffort.js'

test('an attempted trial is not adoption and manual edits remove credit', () => {
  const report = { analysis: { turns: 2, replies: 1, review: { rows: [{ id: 'A' }] } } }
  const attempt = { report, ms: 450, targets: 8 }
  assert.equal(lessonProgress(attempt, {}).retained, 0)
  assert.equal(lessonProgress(attempt, {}).review, 1)
  const accepted = {
    ...attempt,
    applied: true,
    report: { used_model: true, ids: ['A', 'B'], picks: [{ family: 'F1', option: 'O1', ids: ['A', 'B'] }] },
  }
  const now = {
    learned_ids: ['A', 'B'],
    selections: [
      { family: 'F1', option: 'O1', ids: ['A'] },
      { family: 'F1', option: 'O2', ids: ['B'] },
    ],
  }
  assert.equal(lessonProgress(accepted, now).retained, 1)
  assert.equal(lessonProgress(accepted, { ...now, learned_ids: [] }).retained, 0)
})

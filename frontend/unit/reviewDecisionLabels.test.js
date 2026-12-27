import test from 'node:test'
import { inReviewFilter, inputStatus, reviewLabels } from '../src/app/workspaceStatus.js'
import assert from 'node:assert/strict'
import { pendingCode, rowLabels, swapTerms } from '../src/features/substituents/drawing/drawingStatus.js'
import { reviewGuide, unassignedLabel } from '../src/features/substituents/review/reviewReason.js'

test('unverified ownership stays distinct from a proven mismatch', () => {
  const pending = { status: 'unassigned', code: 'ownership_pending' }
  const mismatch = { status: 'unassigned', code: 'template_mismatch' }
  assert.equal(rowLabels[pendingCode(pending.code)], '归属未核完')
  assert.equal(reviewGuide(pending.code, pending.status)[0], '归属未核完')
  assert.equal(unassignedLabel([pending]), '归属未核完')
  assert.equal(unassignedLabel([mismatch]), '未匹配')
  assert.equal(unassignedLabel([pending, mismatch]), '待分配')
  assert.equal(rowLabels[pendingCode('unknown')], '原因待核对')
  assert.equal(pending.status, 'unassigned')
})

test('two identically named bridges use the remaining example and actual option in its family', () => {
  const families = ['CC', 'CCC'].map((chain, i) => ({
    key: 'f' + i,
    ids: ['x' + i],
    options: [1, 2].map((n) => ({
      key: 'o' + n,
      assignments: {
        ['x' + i]: ['[*:' + n + ']O' + chain + '[*:3]', 'Cl[*:' + (3 - n) + ']'],
      },
    })),
  }))
  const choice = {
    picks: [
      { family: 'f0', option: 'o1', ids: ['x0'] },
      { family: 'f1', option: 'o2', ids: ['x1'] },
    ],
  }
  assert.deepEqual(swapTerms(choice, 'x1', families), ['[*:2]OCCC[*:3]', 'Cl[*:1]'])
  assert.deepEqual(swapTerms(choice, 'x0', families), ['[*:1]OCC[*:3]', 'Cl[*:2]'])
  assert.deepEqual(swapTerms(choice, 'missing', families), [])
  assert.deepEqual(swapTerms(choice, 'x1', families.slice(0, 1)), [])
})

test('pending ownership is in the review filter, apart from true mismatches', () => {
  const raw = [
    { id: 'a', status: 'unassigned', code: 'ownership_pending' },
    { id: 'b', status: 'verified' },
    { id: 'c', status: 'unassigned', code: 'template_mismatch' },
  ]
  const selected = (filter) => raw.filter((r) => inReviewFilter(inputStatus(r), filter)).map((r) => r.id)
  assert.deepEqual(selected('pending'), ['a'])
  assert.deepEqual(selected('out'), ['c'])
  assert.equal(reviewLabels[inputStatus(raw[0])], '归属未核完')
  assert.equal(raw[0].status, 'unassigned')
})

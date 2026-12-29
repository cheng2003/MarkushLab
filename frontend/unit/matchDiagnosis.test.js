import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  candidateImpact,
  diagnosisGroups,
  diagnosisGuide,
  distinctPaths,
  validAtoms,
} from '../src/features/substituents/drawing/diagnosisGroups.js'

const ring = {
  id: '001',
  code: 'ownership_pending',
  diagnosis: { kind: 'stereo_mapping', sites: ['R9'], alternatives: [{ atoms: [0, 1] }, { atoms: [6, 4] }] },
}
const fixed = { id: '002', code: 'template_mismatch', diagnosis: { kind: 'fixed_part' } }

test('distinguish pending assignments from actual misses without adding input warnings or duplicating rows', () => {
  const rows = [fixed, ring, { ...ring, id: '003' }, { id: '004', code: 'template_mismatch' }]
  const groups = diagnosisGroups(rows)
  assert.deepEqual(
    groups.map((g) => g.items.map((row) => row.id)),
    [['001', '003'], ['002'], ['004']],
  )
  assert.equal(groups[0].title, '可还原，归属待核')
  assert.equal(groups[1].title, '固定结构不符')
  const review = diagnosisGuide({ ...fixed, diagnosis: { kind: 'bond_review' } })
  assert.equal(review.title, '需核对键型')
  assert.match(review.next, /芳香性/)
  assert.equal(groups[2].title, '未找到完整拆分')
  assert.equal(diagnosisGuide({ ...fixed, code: 'mapping_limit' }).title, '搜索未完成')
  assert.equal(diagnosisGuide({ code: 'calculation_failed' }).title, '计算失败')
  assert.equal(
    diagnosisGuide({ code: 'template_mismatch', diagnosis: { kind: 'chain_domain' } }).title,
    '碳链条件不符',
  )
  assert.equal(diagnosisGuide({ code: 'stereo_conflict' }).title, '构型冲突')
  assert.equal(diagnosisGuide({ code: 'stereo_missing' }).title, '构型待补全')
  assert.equal(
    diagnosisGuide({ code: 'ownership_pending', diagnosis: { kind: 'future' } }).title,
    '归属未核完',
  )
  assert.deepEqual(
    rows.map((r) => r.id),
    ['002', '001', '003', '004'],
  )
})

test('atom overlays are zero-based, valid as a whole and cannot invent distinguishable alternatives', () => {
  assert.deepEqual(validAtoms([0, 2], 3), [0, 2])
  for (const atoms of [[0, 3], [0, -1], ['0'], [2.5], undefined, [1, 1]]) {
    assert.deepEqual(validAtoms(atoms, 3), [])
  }
  assert.deepEqual(distinctPaths(ring.diagnosis), ring.diagnosis.alternatives)
  for (const alternatives of [
    [],
    [{}],
    [{ atoms: [0, 1] }, { atoms: [1, 0] }],
    [{ atoms: [0] }, { atoms: [] }],
  ]) {
    assert.deepEqual(distinctPaths({ ...ring.diagnosis, alternatives }), [])
  }
  assert.deepEqual(distinctPaths({ ...ring.diagnosis, kind: 'mapping_limit' }), [])
})

test('compare per-id candidate sets without counting duplicates, auto selection, or invalid inputs as changes', () => {
  const original = {
    auto_ids: ['A', 'B'],
    families: [{ ids: ['B', 'C', 'D'] }],
    pending: [
      { id: 'E', code: 'ownership_pending' },
      { id: 'F', code: 'template_mismatch' },
      { id: 'G', code: 'invalid_input' },
    ],
  }
  const next = {
    auto_ids: ['D', 'E'],
    families: [{ ids: ['A', 'B', 'E'] }],
    pending: [
      { id: 'C', code: 'stereo_conflict' },
      { id: 'F', code: 'search_limited' },
      { id: 'G', code: 'invalid_input' },
    ],
  }
  assert.deepEqual(candidateImpact(original, next), { gained: ['E'], lost: ['C'], pending: ['F'] })
})

import test from 'node:test'
import assert from 'node:assert/strict'
import { reviewFocus, visibleRows } from '../src/features/substituents/review/reviewFilters.js'

const batch = (n = 40) =>
  Array.from({ length: n }, (_, i) => ({ line: i + 2, id: 'c' + i, status: 'verified' }))
const summaryFor = (rows) => ({ rows: rows.map(({ id, line }) => ({ id, line, status: 'automatic' })) })
test('priority groups unresolved rows and evidenced changes without dropping a warning or changing status', () => {
  const rows = batch()
  rows[10].status = 'unassigned'
  rows[11].status = 'review'
  rows[12].status = 'skipped'
  const summary = summaryFor(rows)
  summary.ownership_changes = [{ id: 'c11' }, { id: 'c15' }]
  summary.cut_changes = [{ id: 'c15' }, { id: 'c16' }]
  const events = [
    { ...rows[23], disposition: 'undo' },
    { ...rows[23], disposition: 'excluded' },
  ]
  const snapshot = structuredClone(rows)
  const priority = reviewFocus(rows, summary, events)
  assert.ok(priority.enabled)
  assert.deepEqual([...priority.lines], [12, 13, 17, 18, 25])
  assert.match(priority.changes.get(17), /归属变化.*常规切口/)
  assert.match(priority.changes.get(25), /撤回.*排除/)
  const args = { rows, filter: 'priority', mode: 'matrix', keyword: '', priority }
  assert.deepEqual(visibleRows(args), [rows[10], rows[11], rows[15], rows[16], rows[23]])
  assert.deepEqual(visibleRows({ ...args, filter: '', mode: 'issues' }), rows.slice(10, 12))
  assert.deepEqual(visibleRows({ ...args, filter: '' }), rows)
  assert.deepEqual(rows, snapshot)
})
test('stale or duplicate ids, protected rows and unbound changes do not become false priority items', () => {
  const rows = batch()
  rows[5].id = rows[4].id
  const summary = summaryFor(rows)
  summary.rows[1].line = 500
  summary.rows[2].status = 'protected'
  summary.cut_changes = [{ id: 'c4' }, { id: 'c1' }, { id: 'c2' }, { id: 'other' }]
  const stale = [{ id: 'c5', line: 13, disposition: 'undo' }]
  const priority = reviewFocus(rows, summary, stale)
  assert.equal(priority.lines.size, 0)
  assert.equal(priority.enabled, false)
})
test('small, clean, or mostly unresolved batches keep the full matrix', () => {
  for (const [n, exceptions, enabled] of [
    [4, 1, false],
    [31, 1, false],
    [32, 1, true],
    [50, 0, false],
    [50, 25, true],
    [50, 26, false],
  ]) {
    const rows = batch(n)
    for (const row of rows.slice(0, exceptions)) row.status = 'invalid'
    assert.equal(reviewFocus(rows).enabled, enabled)
  }
})

test('seeded combinations keep line order, every unresolved record and only evidenced differences', () => {
  // UI stress cases, not chemistry labels or a model of project frequencies.
  let seed = 20261227
  const pick = (n) => Math.floor(((seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 2 ** 32) * n)
  const statuses = ['ambiguous', 'unconfirmed', 'review', 'unverified', 'unassigned', 'invalid', 'excluded']
  for (let run = 0; run < 128; run++) {
    const rows = batch(2 + pick(650))
    const summary = { ...summaryFor(rows), ownership_changes: [], cut_changes: [] }
    const events = []
    const expected = []
    const rate = [0, 1, 5, 15, 50, 80, 100][run % 7]
    for (const [i, row] of rows.entries()) {
      const needsReview = pick(100) < rate
      const changed = pick(11) === 0
      const exception = pick(19) === 0
      row.status = needsReview ? statuses[pick(statuses.length)] : pick(4) ? 'verified' : 'skipped'
      row.locked = pick(8) === 0
      if (needsReview || changed || exception) expected.push(row.line)
      if (changed) {
        summary.rows[i].status = 'selected'
        const deltas = pick(2) ? summary.ownership_changes : summary.cut_changes
        deltas.push({ id: row.id }, { id: row.id })
      } else if (pick(7) === 0) {
        summary.rows[i].status = 'protected'
        summary.cut_changes.push({ id: row.id })
      }
      if (exception) events.push({ line: row.line, id: row.id, disposition: pick(2) ? 'undo' : 'excluded' })
      if (pick(9) === 0) events.push({ line: row.line, id: 'unrelated', disposition: 'undo' })
    }
    summary.rows.reverse()
    const focus = reviewFocus(rows, summary, events.reverse())
    assert.deepEqual([...focus.lines], expected, 'scenario ' + run)
  }
})

import test from 'node:test'
import assert from 'node:assert/strict'
import {
  drawingSelection, initialChoices, sameChoices,
} from '../src/features/substituents/drawing/drawingSelection.js'

const ids = ['manual', 'deferred', 'fragment', 'batch', 'position', 'excluded', 'undo']
const family = { key: 'F1', ids, options: ['O1','O2','O3'].map(key => ({key})) }
const rule = { id: 'after_unit', options_by_id: Object.fromEntries(ids.map(id => [id, 'O1'])) }

test('an explicit deferral stays pending while fragments, batches and positions retain their own sources', () => {
  const individual = new Map([['manual','O3'], ['deferred','']])
  const picks = [{ ids: ['fragment'], cut: 'c1' }]
  const model = drawingSelection({
    families: [family], individual,
    excluded: new Set(['excluded','undo']), undo: new Set(['undo']),
    fragments: { reserved: new Set(['fragment']), options: new Map([['fragment','O2']]), active: true, picks },
    batches: [{ strategy:'s', ids }],
    plans: new Map([['s', { options_by_id: { manual:'O1', deferred:'O1', fragment:'O1', batch:'O2' } }]]),
    learned: new Set(['manual','excluded','undo']), auto: ['auto'], lock: true, instruction: 'local',
  })
  assert.deepEqual(model.matching(rule), ['position'])
  const before = model.resolvePosition(null)
  const next = model.resolvePosition(rule)
  assert.equal(next.count, 5)
  assert.equal(next.manual, 4)
  assert.equal(next.choices.has('deferred'), false)
  assert.deepEqual(next.selection, {
    selections: [
      { family: 'F1', option: 'O1', ids: ['position'] },
      { family: 'F1', option: 'O2', ids: ['fragment','batch'] },
      { family: 'F1', option: 'O3', ids: ['manual'] },
    ],
    position_pick: { strategy: 'after_unit', ids: ['position'] },
    batches: [{ strategy: 's', ids: ['batch'] }], fragment_picks: picks,
    excluded_ids: ['excluded'], undo_ids: ['undo'], learned_ids: ['manual'],
    instruction: 'local', lock: true,
  })
  assert.deepEqual(model.resolvePosition(null), before)
  assert.equal(before.choices.has('position'), false)
  assert.equal(individual.size, 2)
})

test('only one unambiguous previous suggestion is selected automatically', () => {
  const selected = initialChoices([{ids:['a','b','c'], options:[
    {key:'O1', suggested_ids:['a','b']}, {key:'O2', suggested_ids:['b']},
  ]}])
  assert.deepEqual([...selected], [['a','O1']])
})

test('draft equality ignores individual ordering but retains deferrals and fragment redo', () => {
  const baseline = { individual:[['a','O1'],['b','']], excluded_ids:[], undo_ids:[] }
  assert.equal(sameChoices(baseline, {...baseline, individual:[...baseline.individual].reverse()}), true)
  assert.equal(sameChoices(baseline, {...baseline, individual:[['a','O1']]}), false)
  assert.equal(sameChoices(baseline, {...baseline, fragment_redo:[{ids:['a']}]}), false)
})

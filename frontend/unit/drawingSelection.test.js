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

const scratch = {
  individual: [['a', 'O1'], ['b', '']], position: '',
  excluded_ids: ['c', 'd'], undo_ids: ['e', 'f'], learned_ids: ['g', 'h'],
  manual_ids: ['p', 'q'], suspended_manual_ids: ['c', 'e'],
  batches: [{strategy:'near', ids:['i','j']}],
  fragment_picks: [{fragment:'A', cut:'1', ids:['k','l']}],
  fragment_redo: [{fragment:'B', cut:'2', ids:['m','n']}, {fragment:'C', cut:'3', ids:['o']}],
}
for (const key of ['excluded_ids','undo_ids','learned_ids','manual_ids','suspended_manual_ids','individual','fragment_picks','fragment_redo','batches']) {
  test('scratch rejects duplicate, missing or malformed '+key, () => {
    const rows = scratch[key]
    const duplicate = key==='individual' ? [['a','bad'], ...rows] : [rows[0], rows[0]]
    for (const value of [duplicate, rows.slice(1), null, false, '', {}, [null], [0]]) {
      const wrong = {...scratch, [key]:value}
      assert.equal(sameChoices(wrong, scratch), false)
      assert.equal(sameChoices(scratch, wrong), false)
    }
    const empty = {...scratch, [key]:[]}
    for (const invalid of [null, false, '', 0]) {
      assert.equal(sameChoices({...empty,[key]:invalid},empty),false)
    }
  })
}

test('scratch accepts ID permutations but not reordered actions or extra tuple fields', () => {
  const reversed = Object.fromEntries(Object.entries(scratch).map(([key,rows]) => [key,
    !Array.isArray(rows) ? rows : rows[0].ids ?
      rows.map(({ids,...rest}) => ({ids:[...ids].reverse(),...rest})) : [...rows].reverse()]))
  assert.equal(sameChoices(scratch, reversed), true)
  assert.equal(sameChoices(scratch, {...scratch,fragment_redo:[...scratch.fragment_redo].reverse()}),false)
  assert.equal(sameChoices(scratch, {...scratch,individual:[['a','O1',true],['b','']]}),false)
  for (const key of ['batches','fragment_picks','fragment_redo']) {
    for (const ids of [null, [], [1], [''], [scratch[key][0].ids[0],scratch[key][0].ids[0]]]) {
      const wrong = {...scratch, [key]:[{...scratch[key][0],ids}]}
      assert.equal(sameChoices(wrong, wrong),false)
    }
  }
})

test('scratch validates action keys and allows separate fragments sharing a molecule', () => {
  const first = scratch.fragment_picks[0]
  const linked = {...scratch, fragment_redo:[{...first,fragment:'B'}]}
  assert.equal(sameChoices(linked, linked),true)
  const batch = scratch.batches[0]
  for (const fields of [
    {fragment_redo:[first]}, {fragment_picks:[{...first,extra:1}]},
    {fragment_redo:[{...first,fragment:1}]}, {fragment_picks:[{...first,cut:false}]},
    {batches:[batch,batch]}, {batches:[{...batch,strategy:''}]},
    {individual:[['a',null]]}, {individual:[['b',''],['b','']]},
  ]) {
    const invalid = {...scratch,...fields}
    assert.equal(sameChoices(invalid,invalid),false)
  }
})

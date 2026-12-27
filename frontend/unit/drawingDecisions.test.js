import test from 'node:test'
import assert from 'node:assert/strict'
import {
  comparisonAction, decisionDraft, drawingReducer, initialDecisions, retryBatches,
} from '../src/features/substituents/drawing/drawingDecisions.js'
import { drawingSelection } from '../src/features/substituents/drawing/drawingSelection.js'
import { resolveFragments } from '../src/features/substituents/drawing/previewTasks.js'

const ids = ['a', 'b', 'c']
const family = {
  key: 'F1', ids,
  options: ['O1', 'O2'].map(key => ({key, assignments: {a: [], b: [], c: []}})),
}
const plan = {id: 'near', options_by_id: {a: 'O1', b: 'O1', c: 'O1'}}
const plans = new Map([[plan.id, plan]])
const book = {fragments: [{
  id: 'frag', rows: ids.map(id => ({id, state: 'available'})),
  cuts: [{id: 'cut', options_by_id: {a: ['O1'], b: ['O1'], c: ['O1']}}],
}]}
const pick = {fragment: 'frag', cut: 'cut', ids}
const trial = {result: {excluded_ids: [], undoable_ids: ['a','b'], previous_batch_ids: ['b']},
  jobId: 'J', instruction: 'local'}
const start = (restored, taught = new Map()) => initialDecisions({trial: {...trial, restored}, taught})
const draft = state => decisionDraft(state, 'H', trial.jobId, trial.instruction)
function selected(state, catalog = book) {
  const {picks, redo} = state.fragments
  const fragments = {picks, redo, reserved: new Set(picks.flatMap(item => item.ids)), active: !!picks.length,
    ...resolveFragments(catalog, picks)}
  return drawingSelection({...state, fragments, plans, families: [family], auto: [],
    instruction: trial.instruction}).resolvePosition(plans.get(state.position)).selection
}

test('restore preserves the draft but never revives examples or confirmation', () => {
  const taught = new Map([['a','O1'], ['b','O1']])
  const original = start(null, taught)
  assert.strictEqual(original.initial, original.individual)
  assert.deepEqual([...original.examples], [['a', {option: 'O1', previous: true}]])
  const locked = drawingReducer(original, {type: 'lock', checked: true})
  assert.equal(selected(locked).lock, true)
  const snapshot = draft(locked)
  assert.deepEqual(snapshot, {expected_head: 'H', job_id: 'J', instruction: 'local',
    individual: [...taught], position: '', undo_ids: [], excluded_ids: []})
  const restored = start(snapshot, taught)
  assert.equal(restored.examples.size, 0)
  assert.equal(selected(restored).lock, false)
  assert.deepEqual(draft(restored), snapshot)
})

test('a manual decision or deferral detaches only those IDs from both fragment histories', () => {
  const all = drawingReducer(start(), {type: 'applyFragment', pick, book})
  const edited = drawingReducer(all, {type: 'choose', ids: ['a'], option: 'O2'})
  const undone = drawingReducer(edited, {type: 'undoFragment'})
  const held = drawingReducer(undone, {type: 'choose', ids: ['b'], option: ''})
  assert.deepEqual(draft(held).fragment_redo, [{...pick, ids: ['c']}])
  const again = drawingReducer(start(draft(held)), {type: 'replayFragment', book, held: () => ''})
  assert.deepEqual(selected(again), {
    selections: [{family: 'F1', option: 'O1', ids: ['c']}, {family: 'F1', option: 'O2', ids: ['a']}],
    excluded_ids: [], undo_ids: [], lock: false, instruction: 'local',
    fragment_picks: [{...pick, ids: ['c']}],
    manual_ids: ['a'],
  })
  assert.deepEqual(draft(all).fragment_picks, [pick])
  assert.strictEqual(drawingReducer(again, {type: 'applyFragment', book, pick}), again)
})

test('withdrawing and cancelling restores exclusion without reapplying an old fragment', () => {
  const previous = start({individual: [], fragment_picks: [pick]})
  const excluded = drawingReducer(previous, {type: 'exclude', id: 'b'})
  const withdrawn = drawingReducer(excluded, {type: 'withdraw', id: 'b'})
  assert.deepEqual(selected(withdrawn).excluded_ids, [])
  assert.deepEqual(selected(withdrawn).undo_ids, ['b'])
  const cancelled = drawingReducer(withdrawn, {type: 'withdraw', id: 'b'})
  assert.deepEqual(selected(cancelled), selected(excluded))
  const released = drawingReducer(cancelled, {type: 'exclude', id: 'b'})
  assert.deepEqual(selected(released).fragment_picks, [{...pick, ids: ['a','c']}])
})

test('releasing a deferral restores taught IDs and resetting manual choices keeps the fragment history', () => {
  const taught = new Map([['a', 'O2']])
  const fragment = {...pick, ids: ['c']}
  const picked = drawingReducer(start(null, taught), {type: 'applyFragment', pick: fragment, book})
  const revised = drawingReducer(picked, {type: 'reviseFragment', pick: fragment})
  const deferred = drawingReducer(revised, {type: 'choose', ids: ['a', 'b'], option: ''})
  assert.deepEqual(draft(deferred).individual, [['a', ''], ['b', '']])
  const released = drawingReducer(deferred, {type: 'releaseHeld', ids: ['a', 'b'], taught})
  assert.deepEqual(draft(released).individual, [...taught])
  const manual = drawingReducer(released, {type: 'choose', ids: ['a'], option: 'O1'})
  const reset = drawingReducer(manual, {type: 'resetIndividual', taught})
  assert.equal(reset.examples.size, 0)
  assert.deepEqual(draft(reset).individual, [['a', 'O2']])
  assert.deepEqual(draft(reset).fragment_redo, [fragment])
  assert.deepEqual(draft(picked).fragment_picks, [fragment])
})

test('comparison validation is atomic and a local edit survives undoing a lesson', () => {
  const pick = {family: 'F1', option: 'O1', ids}
  const context = {positions: [plan], families: [family], matching: () => ids, untouched: () => true}
  assert.equal(comparisonAction({picks: [pick, pick]}, context), null)
  assert.equal(comparisonAction({picks: [{...pick, ids: ['stale']}]}, context), null)
  const auto = drawingReducer(start(), comparisonAction({picks: [pick], choice: 'near'}, context))
  assert.deepEqual(selected(auto).position_pick, {strategy: 'near', ids})
  const restricted = {...context, untouched: id => id !== 'a'}
  const action = comparisonAction({picks: [pick]}, restricted, ['b','c'])
  const learned = drawingReducer(start(), action)
  assert.deepEqual(selected(learned).learned_ids, ['b','c'])
  assert.equal(learned.individual.has('a'), false)
  const manual = drawingReducer(learned, {type: 'choose', ids: ['c'], option: 'O2'})
  const kept = drawingReducer(manual, {type: 'undoLesson'})
  assert.deepEqual([...kept.individual], [['c','O2']])
  assert.deepEqual([...kept.examples], [['c',{option: 'O2'}]])
  assert.equal(kept.learned.size, 0)
})

test('batch redo narrows after edits and never overwrites a new position or a manual decision', () => {
  const batch = {strategy: 'near', ids}
  const state = drawingReducer(start({individual: [], fragment_redo: [pick]}), {type: 'batch', batch})
  assert.equal(draft(state).fragment_redo, undefined)
  const reverted = drawingReducer(state, {type: 'undoBatch'})
  const adjusted = drawingReducer(reverted, {type: 'choose', ids: ['a'], option: 'O2'})
  const retry = retryBatches(adjusted.redo, plans, id => id === 'b')
  assert.deepEqual(retry, [{strategy: 'near', ids: ['b']}])
  const restored = drawingReducer(adjusted, {type: 'batch', batch: retry[0], redo: retry.slice(1)})
  const position = drawingReducer(restored, {type: 'position', value: 'near', ids: ['c']})
  assert.deepEqual(selected(position).batches, retry)
  assert.deepEqual(selected(position).position_pick, {strategy: 'near', ids: ['c']})
  assert.deepEqual(selected(position).selections.map(x => x.ids), [['b','c'],['a']])
  assert.deepEqual(adjusted.redo, [batch])
})

test('changing one undone fragment never gives another undone fragment to a position rule', () => {
  const catalog = {fragments: ['a', 'b'].map(id => ({
    id, rows: [{id, state: 'available'}],
    cuts: ['O1', 'O2'].map(option => ({id: option, options_by_id: {[id]: [option]}})),
  }))}
  const apply = (state, id, cut) => drawingReducer(state, {
    type: 'applyFragment', book: catalog, pick: {fragment: id, cut, ids: [id]},
  })
  const both = apply(apply(start(null), 'a', 'O1'), 'b', 'O2')
  const undoBoth = state => ['b', 'a'].reduce(current =>
    drawingReducer(current, {type: 'undoFragment'}), state)
  const scoped = drawingReducer(both, {type: 'position', value: 'near', ids: ['c']})
  const undone = undoBoth(scoped)
  const changed = apply(undone, 'a', 'O2')
  for (const state of [undone, changed, start(draft(changed))]) {
    assert.deepEqual(selected(state, catalog).position_pick, {strategy: 'near', ids: ['c']})
  }
  assert.deepEqual(draft(changed).fragment_redo, [{fragment: 'b', cut: 'O2', ids: ['b']}])
  const replayed = drawingReducer(changed, {type: 'replayFragment', book: catalog, held: () => ''})
  assert.deepEqual(selected(replayed, catalog).selections.map(x => x.ids), [['c'], ['a', 'b']])
  assert.equal(draft(apply(undoBoth(both), 'a', 'O2')).fragment_redo, undefined)
})

test('same-value manual confirmation survives a scratch, never an implicit demonstration', () => {
  const taught = new Map([['a', 'O1'], ['b', 'O1']])
  const initial = start(null, taught)
  const choose = (state, option) => drawingReducer(state, { type: 'choose', ids: ['b'], option })
  const manual = choose(initial, 'O1')
  assert.deepEqual(selected(manual).manual_ids, ['b'])
  assert.deepEqual(draft(manual).manual_ids, ['b'])
  assert.equal(manual.examples.get('b').demonstrate, undefined)
  const teaching = drawingReducer(manual, {type: 'demonstrate', id: 'b', checked: true})
  assert.equal(teaching.examples.get('b').demonstrate, true)
  assert.equal(choose(teaching, 'O2').examples.get('b').demonstrate, undefined)
  const excluded = drawingReducer(teaching, {type:'exclude', id:'b'})
  assert.equal(selected(excluded).manual_ids, undefined)
  assert.equal(excluded.examples.get('b')?.demonstrate, undefined)
  const restored = start(draft(teaching), taught)
  assert.deepEqual(selected(restored).manual_ids, ['b'])
  assert.equal(restored.examples.get('b')?.demonstrate, undefined)
  assert.equal(selected(choose(teaching, '')).manual_ids, undefined)
  assert.equal(selected(drawingReducer(teaching, {type: 'resetIndividual', taught})).manual_ids, undefined)
})

test('draft suspends a manual override until all exclusions and withdrawals are cancelled', () => {
  const taught = new Map([['b', 'O1']])
  for (const option of ['O1', 'O2']) {
    for (const masks of [['exclude'], ['withdraw'], ['exclude', 'withdraw']]) {
      const batch = drawingReducer(start(null, taught), {type: 'batch', batch: {strategy: 'near', ids}})
      const manual = drawingReducer(batch, {type: 'choose', ids: ['b'], option})
      const teaching = drawingReducer(manual, {type: 'demonstrate', id: 'b', checked: true})
      const toggle = (state, type) => drawingReducer(state, {type, id: 'b'})
      const suspended = masks.reduce(toggle, teaching)
      const scratch = draft(suspended)
      assert.equal(scratch.manual_ids, undefined)
      assert.deepEqual(scratch.suspended_manual_ids, ['b'])
      assert.deepEqual(scratch.batches, [{strategy: 'near', ids: ['a','c']}])
      const cached = start(scratch, taught)
      assert.deepEqual(draft(cached), scratch)
      assert.equal(selected(cached).manual_ids, undefined)
      assert.equal(selected(cached).suspended_manual_ids, undefined)
      const active = masks.reduce(toggle, cached)
      assert.deepEqual(selected(active), selected(masks.reduce(toggle, suspended)))
      assert.deepEqual(selected(active).manual_ids, ['b'])
      assert.equal(draft(active).suspended_manual_ids, undefined)
      assert.deepEqual(active.examples.get('b'), {option})
      assert.equal(active.lock, false)
    }
  }
})

test('only newly filled non-position comparison picks are marked as batch results', () => {
  const picks = [{family: family.key, option: 'O1', ids}]
  const manual = drawingReducer(start(), {type: 'choose', ids: ['a'], option: 'O2'})
  const context = {positions: [plan], families: [family], matching: () => ids, untouched: id => id !== 'a'}
  const filled = drawingReducer(manual, comparisonAction({picks}, context))
  assert.deepEqual(selected(filled).learned_ids, ['b','c'])
  assert.deepEqual(selected(filled).manual_ids, ['a'])
  assert.deepEqual(selected(start(draft(filled))), selected(filled))
  assert.deepEqual(selected(drawingReducer(filled, {type: 'undoLesson'})), selected(manual))
  const position = drawingReducer(start(), comparisonAction({picks, choice: 'near'}, {...context, untouched: () => true}))
  assert.deepEqual(selected(position).position_pick, {strategy: 'near', ids})
  assert.equal(selected(position).learned_ids, undefined)
})

test('preflight fills remain batch choices through scratch and edits without relabelling a prior cut', () => {
  const report = {selections: [{family: 'F1', option: 'O1', ids}], learned_ids: ['b','c']}
  const taught = new Map([['a','O1']])
  const first = initialDecisions({trial: {...trial, report}, taught})
  assert.deepEqual(selected(first).learned_ids, ['b','c'])
  const restored = start(draft(first), taught)
  assert.deepEqual(selected(restored), selected(first))
  const manual = drawingReducer(restored, {type: 'choose', ids: ['b'], option: 'O1'})
  assert.deepEqual(selected(manual).learned_ids, ['c'])
  assert.deepEqual(selected(manual).manual_ids, ['b'])
  const reset = drawingReducer(manual, {type: 'undoLesson'})
  assert.deepEqual([...reset.individual], [['a','O1'], ['b','O1']])
})


test('an unattributed selection from an older draft never submits as a legacy example', () => {
  const restored = {...draft(start()), individual: [['a', 'O2']]}
  const state = start(restored)
  const resolve = state => drawingSelection({...state, restored: true, plans, families: [family],
    fragments: {options: new Map(), reserved: new Set()}, auto: [], instruction: ''}).resolvePosition().selection
  assert.deepEqual(resolve(state).manual_ids, [])
  assert.deepEqual(resolve(state).selections, [{family: 'F1', option: 'O2', ids: ['a']}])
  const confirmed = drawingReducer(state, {type: 'choose', ids: ['a'], option: 'O2'})
  assert.deepEqual(resolve(confirmed).manual_ids, ['a'])
  assert.equal(confirmed.examples.get('a').demonstrate, undefined)
})

import test from 'node:test'
import assert from 'node:assert/strict'
import { reviewKeys, restoreFilters, visibleRows } from '../src/features/substituents/review/reviewFilters.js'

const keys = reviewKeys('alice','/projects/1','batch')
const row = {line:2, id:'001', status:'verified', cells:{R:[{id:8}]}}
const column = {key:'R', group:'series', slot:'R1', values:[{id:8,term:'t'}]}
const data = {digest:'new', rows:[row], variables:[column], counts:{verified:1}}
const context = {...keys, data, line:2, revision:'rev'}
const prior = {line:2, group:'series', slot:'R1', value:4, valueFilter:'4', term:'t',
  digest:'old', mode:'issues', filter:'excluded'}
const read = (saved, trace=null) => key => JSON.stringify(key===keys.prefs ? saved : trace)

test('a new digest resolves one matching term and discards stale numeric IDs and unavailable filters', () => {
  const initial = restoreFilters(context, read(prior))
  assert.equal(initial.mode,'matrix')
  assert.equal(initial.filter,'')
  assert.equal(initial.valueFilter,'8')
  assert.deepEqual(initial.choice,{key:'R',id:null})
  const duplicate = {...column,values:[...column.values,{id:9,term:'t'}]}
  const ambiguous = restoreFilters({...context,data:{...data,variables:[duplicate]}}, read(prior))
  assert.equal(ambiguous.valueFilter,'')
})

test('a writing trace overrides saved position only on the matching version and line', () => {
  const trace = {step:'document',line:2,from:'rev',key:'linked'}
  const saved = {...prior, digest:data.digest}
  assert.deepEqual(restoreFilters(context,read(saved,trace)).choice,trace)
  for (const stale of [{...trace,from:'old'},{...trace,line:3}]) {
    assert.deepEqual(restoreFilters(context,read(saved,stale)).choice,{key:'R',id:4})
  }
  assert.equal(restoreFilters(context,()=>{throw Error('storage disabled')}).choice,null)
})

test('a saved event may display a verified row but still respects exact ID and value filters', () => {
  const events = [{line:2,disposition:'excluded'}]
  const filters = {events, mode:'issues', filter:'excluded', rows:[row], keyword:' 001 ', valueFilter:'8', column}
  assert.deepEqual(visibleRows(filters),[row])
  assert.deepEqual(visibleRows({...filters,keyword:'01'}),[])
  assert.deepEqual(visibleRows({...filters,valueFilter:'3'}),[])
  assert.deepEqual(visibleRows({...filters,events:[]}),[])
  for (const other of [reviewKeys('bob','/projects/1','batch'),reviewKeys('alice','/projects/2','batch'),reviewKeys('alice','/projects/1','batch2')]) {
    assert.notEqual(other.prefs,keys.prefs)
    assert.notEqual(other.trace,keys.trace)
  }
})

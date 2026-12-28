import test from 'node:test'
import assert from 'node:assert/strict'
import {choiceSummary} from '../src/features/substituents/drawing/choiceSummary.js'

test('摘要按编号去重，撤回优先于排除，单独选择覆盖批选',()=>{
  const draft={undo_ids:['u'],excluded_ids:['u','e'],individual:[['a','pick'],['b',null],['e','pick']],
    batches:[{ids:['a','b','c','u']},{ids:['c','d','e']}]}
  assert.equal(choiceSummary(draft),'逐条选择 1 条，排除 1 条，撤回 1 条，整批选择 2 条，暂不采用 1 条')
})

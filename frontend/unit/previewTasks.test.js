import test from 'node:test'
import assert from 'node:assert/strict'
import {resolveFragments,previewScope,previewRows,eligibility} from '../src/previewTasks.js'

const empty=resolveFragments(null,[])
const rows=['a','b','c'].map((id,i)=>({id,line:i+2,state:'available'}))
const ab={id:'ab',sites:['A','B'],rows,cuts:[{id:'1',options_by_id:{a:['x','y'],b:['z'],c:['w']}}]}
const cd={id:'cd',sites:['C','D'],rows:rows.slice(0,1),cuts:[{id:'2',options_by_id:{a:['x']}}]}
const held=id=>id==='c'?'manual':''

test('a locked or already assigned row is a source but not an open task',()=>{
  const scope=previewScope([ab,cd],empty,held,new Set(['a','b']),'A')
  assert.equal(scope.pendingCount,2)
  assert.equal(scope.pending.length,1)
  assert.equal(scope.sources.size,3)
  assert.deepEqual([...scope.pendingRows],['a','b'])
  const impact=eligibility(ab,ab.cuts[0],empty,held)
  assert.deepEqual(Object.fromEntries(impact.groups),{waiting:['a'],available:['b'],manual:['c']})
  const filtered=previewScope([ab,cd],empty,held,new Set(['a','b']),'R3')
  assert.equal(filtered.pending.length,0)
  assert.equal(filtered.pendingCount,2)
})

test('a linked decision stays pending until a unique whole-row option is proven',()=>{
  const picks=[{fragment:'ab',cut:'1',ids:['a','b']}]
  const book={fragments:[ab,cd]}
  const linked=resolveFragments(book,picks)
  assert.equal(linked.options.size,1)
  assert.deepEqual([...previewScope(book.fragments,linked,held,new Set(['a'])).pendingRows],['a'])
  const done=resolveFragments(book,[...picks,{fragment:'cd',cut:'2',ids:['a']}])
  assert.deepEqual([...done.options],[['a','x'],['b','z']])
  assert.equal(previewScope(book.fragments,done,held,new Set()).pendingCount,0)
  assert.equal(resolveFragments(book,[...picks,...picks]),null)
})

test('zero extractable fragments never clears unresolved families',()=>{
  const remaining=new Set(Array.from({length:569},(_,i)=>String(i)))
  assert.equal(previewScope([],empty,held,remaining).other.length,569)
})

test('each source line and its own evidence survive empty and duplicate display IDs',()=>{
  const records=['','a','a','b','c','d'].map((id,line)=>({id,line}))
  const report=previewRows(records,{auto:['a','b'],protectedIds:['b'],excluded:new Set(),undo:new Set(),
    individual:new Map(),choices:new Map(),remaining:new Set(['d']),linked:new Set(['d']),
    pending:[{id:'c',code:'calculation_failed'}],summary:{rows:[{line:4,id:'c',retained:['旧式']}]}})
  assert.deepEqual(report.map(r=>r.line),[0,1,2,3,4,5])
  assert.deepEqual(report.map(r=>r.state),['导入异常','导入异常','导入异常','自动匹配','计算未完成','需联选'])
  assert.deepEqual(report[4].previous,['旧式'])
  assert.equal(report[3].protected,true)
})

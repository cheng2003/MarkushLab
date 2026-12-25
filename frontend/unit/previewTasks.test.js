import test from 'node:test'
import assert from 'node:assert/strict'
import {fragmentHolds,selectionOrigins,sourceCut,replayable,evidenceTasks,pendingCategory,resolveFragments,previewScope,previewRows,eligibility} from '../src/features/substituents/drawing/previewTasks.js'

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
  assert.deepEqual(report.map(r=>r.state),['导入异常','导入异常','导入异常','自动匹配','计算失败','需联选'])
  assert.deepEqual(report[4].previous,['旧式'])
  assert.equal(report[3].protected,true)
})

test('group evidence within one job by valid source line and reason, keeping every location',()=>{
  const row={id:'A',line:9}
  const pending={id:'A',code:'template_mismatch'}
  const issues=Array.from({length:9},(_,i)=>({id:'A',reason:pending.code,sites:['R'+i]}))
  const mapping={id:'A',reason:'mapping',sites:['R4']}
  const evidence=evidenceTasks([row],[pending],[...issues,mapping,{...mapping,sites:['R5']},{...mapping,line:10}])
  assert.deepEqual(evidence.attached.get(pending),issues)
  assert.deepEqual(evidence.other.map(g=>g.entries.length),[2,1])
  assert.equal(evidence.other[1].source,null)
  assert.equal(evidenceTasks([row,{...row,line:12}],[pending],issues).other.length,9)
  assert.equal(evidenceTasks([row],[],[{id:'A'},{id:'A'}]).other.length,2)
})
test('search, calculation errors and unknown reasons cannot become template mismatches',()=>{
  assert.deepEqual(['search_limited','timeout','calculation_failed','new_code','template_mismatch'].map(pendingCategory),
    ['搜索未完成','搜索未完成','计算失败','原因待核对','暂未匹配'])
})

test('redo can only narrow an original pick, never grow it or enter a conflict',()=>{
  const book={fragments:[ab,cd]}
  const pick={fragment:'ab',cut:'1',ids:['a','c']}
  assert.deepEqual(replayable(book,[],pick,held).ids,['a'])
  assert.equal(replayable(book,[],pick,()=>true),null)
  assert.equal(replayable(book,[],{...pick,cut:'old'},held),null)
  assert.equal(resolveFragments(book,[{...pick,ids:['a','a']}]),null)
  assert.equal(resolveFragments(book,[{...pick,ids:[]}]),null)
  const linked={...cd,cuts:[{id:'2',options_by_id:{a:['other']}}]}
  const prior=[{fragment:'cd',cut:'2',ids:['a']}]
  assert.equal(replayable({fragments:[ab,linked]},prior,pick,held),null)
  assert.deepEqual(eligibility(ab,ab.cuts[0],resolveFragments({fragments:[linked]},prior),held).groups.get('conflict'),['a'])
})
test('do not invent a previous cut when the whole option maps to two drawings',()=>{
  const item={...ab,cuts:[ab.cuts[0],{...ab.cuts[0],id:'other'}]}
  const choices=new Map([['a','x']])
  assert.equal(sourceCut(item,rows[0],choices),null)
  assert.equal(sourceCut(item,{...rows[0],previous_cut:'other'},choices).id,'other')
})

test('origin markers win over equal options and restored choices are not examples',()=>{
  const selection={selections:[{ids:['a','b','c','d','e','f'],option:'O1'}],
    position_pick:{ids:['a']},learned_ids:['b'],batches:[{ids:['c']}]}
  const examples=new Map([['a',{option:'O1'}],['e',{option:'O1'}]])
  const result=selectionOrigins(selection,new Map([['d','O1']]),examples,new Map(),true)
  assert.equal(result.batched,4)
  assert.deepEqual([...result.samples.keys()],['e'])
  assert.equal(result.origins.get('f'),'暂存恢复，来源待核')
  assert.equal(result.origins.get('e'),'本轮手选')
})

test('editing the displayed provenance cannot turn a manual or old choice into a batch decision',()=>{
  const ids=['f','p','b','l','m','h','t','u']
  const individual=new Map(ids.map(id=>[id,'O1']))
  const selection={selections:[{ids,option:'O1'}],position_pick:{ids:['p']},
    batches:[{ids:['b']}],learned_ids:['l']}
  const result=selectionOrigins(selection,new Map([['f','O1']]),
    new Map([['m',{option:'O1'}],['h',{option:'O1',previous:true}]]),new Map([['t','O1']]),false)
  assert.deepEqual(ids.map(id=>result.originCodes.get(id)),
    ['fragment','position','batch','learned','manual','previous','previous','unverified'])
  assert.equal(result.counts.get('previous'),2)
  assert.equal(result.batched,4)
  result.origins.set('m','原式沿用')
  result.origins.set('h','标签改名')
  const held=fragmentHolds({...result,individual,undo:new Set(),excluded:new Set(),
    choices:new Map(),reserved:new Set()})
  assert.deepEqual(ids.map(held),
    ['adopted','adopted','adopted','adopted','manual','previous','previous','adopted'])
})

test('the filter, gallery and request distinguish row status, eligibility and protected evidence',()=>{
  const undo=new Set(['a']),excluded=new Set(['a','b'])
  const report=previewRows(rows,{auto:['c'],protectedIds:['c'],undo,excluded,individual:new Map(),
    choices:new Map(),remaining:new Set(),pending:[],linked:new Set()})
  assert.deepEqual(report.map(r=>r.code),['undo','excluded','automatic'])
  assert.equal(report[2].protected,true)
  const scope=previewScope([ab],empty,held,new Set(['a','b']))
  assert.equal(scope.pending[0].status,'pending')
  assert.equal(scope.pending[0].state,'待选择')
})

test('current decisions on a reopened row supersede history but never make it batchable',()=>{
  const prior={id:'012',state:'previous',previous_cut:'old'}
  const locked={id:'011',state:'protected',previous_cut:'old'}
  const item={rows:[rows[1],prior,locked],cuts:[{id:'old',options_by_id:{b:['z']}}]}
  for(const action of ['previous','manual','held','undo','excluded','adopted']){
    const {ids,groups}=eligibility(item,item.cuts[0],empty,id=>id==='b'?'':action)
    assert.deepEqual(ids,['b'])
    assert.deepEqual(groups.get(action),['012'])
    assert.deepEqual(groups.get('protected'),['011'])
    const choices=new Map([['012','changed']])
    assert.equal(sourceCut(item,prior,choices,action),action==='previous'?item.cuts[0]:null)
    assert.equal(sourceCut(item,locked,choices,'protected'),item.cuts[0])
  }
})

test('undo takes precedence over exclusion without forgetting an earlier individual choice',()=>{
  const undo=new Set(['012']),excluded=new Set(['012'])
  const state=fragmentHolds({undo,excluded,individual:new Map([['012','new']]),
    originCodes:new Map([['012','manual']]),choices:new Map(),reserved:new Set()})
  assert.equal(state('012'),'undo')
  undo.clear()
  assert.equal(state('012'),'excluded')
  excluded.clear()
  assert.equal(state('012'),'manual')
})

test('releasing an old exclusion updates its label without adding unverified batch options',()=>{
  const row={id:'012',line:2,state:'excluded'}
  const item={...ab,rows:[row],cuts:[{id:'old',options_by_id:{}}]}
  const held=()=>''
  const pending=eligibility(item,item.cuts[0],empty,held)
  assert.deepEqual(pending.ids,[])
  assert.deepEqual(pending.groups.get('review'),['012'])
  assert.equal(previewScope([item],empty,held,new Set(['012'])).check.length,1)
  assert.deepEqual(eligibility(item,item.cuts[0],empty,()=>'manual').groups.get('manual'),['012'])
})

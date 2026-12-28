import test from 'node:test'
import assert from 'node:assert/strict'
import {decisionDraft, drawingReducer, initialDecisions, activeIndividuals} from '../src/features/substituents/drawing/drawingDecisions.js'
import {drawingSelection, initialChoices, sameChoices} from '../src/features/substituents/drawing/drawingSelection.js'
import {eligibility, fragmentHolds, joinGallery, replayable, replacementScope, resolveFragments, selectionOrigins} from '../src/features/substituents/drawing/previewTasks.js'

const rows=['old','manual','changed','held','locked','excluded'].map(id=>({
  id,state:id==='locked'?'protected':'previous',previous_cut:'prior',reselectable:!['manual','locked'].includes(id),
}))
const options=Object.fromEntries(rows.filter(r=>r.reselectable).map(r=>[r.id,['second']]))
const cut={id:'new',options_by_id:options}
const item={id:'one',sites:['R1','R2'],rows,cuts:[cut]}
const book={fragments:[item],gallery:[item]}
const held=id=>({old:'previous',manual:'previous',changed:'manual',held:'held',excluded:'excluded'})[id]||''
const replacement={fragment:'one',cut:'new',ids:['old'],replace_previous:true}
const taught=new Map([['old','first'],['manual','first']])
const trial={result:{excluded_ids:[],undoable_ids:['old','manual'],previous_batch_ids:['old']}}

test('saving a preview without edits preserves the old batch and grants no new manual confirmation',()=>{
  const families=[{key:'F',ids:['old'],options:[
    {key:'first',suggested_ids:['old'],assignments:{old:[]}},
    {key:'second',suggested_ids:[],assignments:{old:[]}},
  ]}]
  const known=initialChoices(families)
  const result={...trial.result,families}
  const original=initialDecisions({trial:{result},taught:known})
  const restored=decisionDraft(original,'H','J','')
  const state=initialDecisions({trial:{result,restored},taught:known})
  const fragments={...state.fragments,...resolveFragments(book,[]),reserved:new Set(),active:false}
  const {selection,choices}=drawingSelection({...state,fragments,families,plans:new Map(),auto:[],restored:true})
    .resolvePosition(null)
  const {originCodes}=selectionOrigins(selection,fragments.options,state.examples,known,true)
  const holds=fragmentHolds({...state,originCodes,choices,reserved:fragments.reserved})
  assert.equal(holds('old'),'previous')
  assert.deepEqual([...replacementScope(joinGallery(book),holds,fragments,true).available],['old'])
  assert.deepEqual(selection.manual_ids,[])
  assert.deepEqual(decisionDraft(state,'H','J',''),restored)
})

test('untouched previous batches stay opt-in after saving untouched or partially changed scratch',()=>{
  const ids=['old','untouched','manual','changed','deferred','excluded','undo','learned','unknown','locked']
  const known=new Map(ids.map(id=>[id,'first']))
  const families=[{key:'F',ids,options:[{key:'first',suggested_ids:ids}]}]
  const result={families,excluded_ids:[],undoable_ids:ids,previous_batch_ids:ids.filter(id=>id!=='unknown'),protected_ids:['locked']}
  const original=initialDecisions({trial:{result},taught:known})
  const current=ids.map(id=>({id,state:id==='locked'?'protected':'previous',reselectable:id!=='unknown'}))
  for(const partial of [false,true]){
    const draft=decisionDraft(original,'H','J','')
    if(partial){
      draft.fragment_picks=[replacement]
      draft.individual=draft.individual.filter(([id])=>id!=='old')
    }
    draft.manual_ids=['manual']
    draft.undo_ids=['undo']
    draft.excluded_ids=['excluded']
    draft.learned_ids=['learned']
    draft.individual=draft.individual.map(([id,option])=>[id,id==='changed'?'different':id==='deferred'?'':option])
    const state=initialDecisions({trial:{result,restored:draft},taught:known})
    const individual=activeIndividuals(state.individual,state.fragments.picks)
    const model=resolveFragments(book,state.fragments.picks)
    const selection={selections:[...individual].map(([id,option])=>({ids:[id],option})),learned_ids:draft.learned_ids}
    const {originCodes}=selectionOrigins(selection,model.options,state.examples,known,true)
    const holds=fragmentHolds({...state,individual,originCodes,choices:individual,reserved:new Set(model.options.keys())})
    const scope=replacementScope([{...item,id:'second-group',rows:current}],holds,model,true)
    assert.deepEqual([...scope.available],partial?['untouched']:['old','untouched'])
    assert.equal(holds('manual'),'manual')
    assert.equal(holds('unknown'),'adopted')
    assert.deepEqual(decisionDraft(state,'H','J','').manual_ids,['manual'])
  }
})

test('replacing last batch is opt-in and never picks individual edits, deferrals or exclusions',()=>{
  const model=resolveFragments(book,[])
  const before=replacementScope(joinGallery(book),held,model,false)
  assert.deepEqual(eligibility(before.items[0],cut,model,before.held).ids,[])
  const active=replacementScope(joinGallery(book),held,model,true)
  assert.deepEqual(eligibility(active.items[0],cut,model,active.held).ids,['old'])
  assert.equal(resolveFragments(book,[{fragment:'one',cut:'new',ids:['old']}]),null)
  const picked=resolveFragments(book,[replacement])
  const after=replacementScope(joinGallery(book),()=>'',picked,false)
  assert.equal(after.items[0].rows[0].previous_cut,undefined)
  assert.equal(rows[0].previous_cut,'prior')
  assert.deepEqual(replayable(book,[],replacement,held),replacement)
  assert.equal(replayable(book,[],replacement,()=> 'manual'),null)
})

test('undo restores the last saved batch without overwriting a later manual decision, including after scratch restore',()=>{
  const initial=initialDecisions({trial,taught})
  const picked=drawingReducer(initial,{type:'applyFragment',pick:replacement,book})
  const draft=decisionDraft(picked,'H','J','')
  assert.deepEqual(draft.individual,[['manual','first']])
  assert.equal(sameChoices(draft,structuredClone(draft)),true)
  const legacy=structuredClone(draft)
  delete legacy.fragment_picks[0].replace_previous
  assert.equal(sameChoices(draft,legacy),false)
  for (const state of [picked,initialDecisions({trial:{...trial,restored:draft},taught})]){
    const effective=s=>activeIndividuals(s.individual,s.fragments.picks)
    assert.equal(effective(state).has('old'),false)
    const undo=drawingReducer(state,{type:'undoFragment'})
    assert.equal(effective(undo).get('old'),'first')
    const redoDraft=decisionDraft(undo,'H','J','')
    assert.deepEqual(redoDraft.individual,[['manual','first']])
    const resumed=initialDecisions({trial:{...trial,restored:redoDraft},taught})
    assert.equal(effective(resumed).get('old'),'first')
    const again=drawingReducer(resumed,{type:'replayFragment',book,held})
    assert.equal(effective(again).has('old'),false)
    const chosen=drawingReducer(again,{type:'choose',ids:['old'],option:'manual'})
    assert.equal(effective(chosen).get('old'),'manual')
    assert.equal(chosen.fragments.picks.length,0)
    assert.deepEqual(decisionDraft(chosen,'H','J','').manual_ids,['old'])
  }
})

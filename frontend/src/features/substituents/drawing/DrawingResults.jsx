import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {FormulaMap,MapCache} from './CutDiagram'
import { useDrawingSave } from './useDrawingSave'
import DrawingLesson from './DrawingLesson'
import BatchCutPlans from './BatchCutPlans'
import FragmentChoices, { useFragments } from './FragmentChoices'
import './PreviewLayout.css'
import {previewRows,evidenceTasks,pendingCategory,selectionOrigins} from './previewTasks'
import { issueName } from '../../../services/api'
import { Field, Mol } from '../../../components/WorkbenchUi'
import { DecisionDialog, planBlocked, SaveImpact } from '../../revisions/RevisionSave'
import DrawingReview, { ComparedFragments, DrawingSummary, PositionChoices, SharedDecisions, TeachingAdvice, suggestedCut, useTeaching } from './DrawingReview'
import ComparisonControls, { useCutComparison } from './CutComparison'
import { toggle, AutomaticMatches, DrawingFamily, FamilyReview } from './DrawingFamilies'
import { AttachmentResults } from '../../structure-editor/AttachmentEditor'
import { NetworkCheck, PendingList } from './NetworkCheck'

function Destinations({rows,origins,counts}) {
  const [filter,setFilter]=useState('')
  const [open,setOpen]=useState(false)
  const groups=new Map()
  for(const row of rows)groups.set(row.state,(groups.get(row.state)||0)+1)
  const chosen=groups.has(filter)?filter:''
  return <details className="preview-destinations" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>查看全部去向（{rows.length} 条）</summary>
    {open&&<div>
      <label>筛选去向 <select value={chosen} onChange={e=>setFilter(e.target.value)}>
        <option value="">全部 {rows.length} 条</option>
        {[...groups].map(([label,n])=><option key={label} value={label}>{label} {n} 条</option>)}
      </select></label>
      {!!counts.size&&<div className="preview-origins" aria-label="选择来源">{[...counts].map(([label,n])=>
        <span key={label}>{label} {n} 条</span>)}</div>}
      {rows.map((r,i)=>!chosen||chosen===r.state?<p key={i}>
        第 {r.line??'未知'} 行 · {r.id||'编号为空'} · {r.state}
        {r.state==='已选择'&&origins.has(r.id)&&' · '+origins.get(r.id)}
        {r.protected&&r.state!=='受保护'&&' · 受保护'}
        {!!r.previous.length&&' · 沿用 '+r.previous.join('、')}
        {r.review&&' · 需复核'}{r.reason&&' · '+(issueName[r.reason]||r.reason)}
      </p>:null)}
    </div>}
  </details>
}

function initialChoices(families) {
  const selected = new Map()
  for (const family of families) {
    for (const id of family.ids) {
      const matches = family.options.filter(option=>option.suggested_ids?.includes(id))
      if (matches.length===1) selected.set(id,matches[0].key)
    }
  }
  return selected
}

function DrawingComparison({path,trial,records,base,menu,busy,setBusy,onPick}) {
  const [focus,setFocus] = useState(menu[0].key)
  const [instruction,setInstruction] = useState('')
  const [error,setError] = useState('')
  const {comparison, trial:option, chooseTrial:choose, compare, clear} = useCutComparison({
    path, body:{...base, family:focus||null}, instruction, onError:setError,
    onBusy:setBusy,
  })
  function change(setValue, value) {
    clear()
    setError('')
    setValue(value)
  }
  const proposal = option?.proposal
  const ids = proposal?.picks.flatMap(p=>p.ids) || []
  return <section className="drawing-family">
    <ComparisonControls title="比较取代基提取方式" available={trial.available} busy={!!busy}
      onCompare={(mode,include)=>{
        if (mode!=='local'&&trial.advice?.pending) trial.advice.discard()
        compare(mode,include)
      }} comparison={comparison} selectedTrial={option?.trial} chooseTrial={choose}>
      <Field label="比较范围"><select value={focus} onChange={e=>change(setFocus,e.target.value)}>
        {menu.map(item=><option key={item.key} value={item.key}>{item.label}</option>)}
      </select></Field>
      <Field label="希望如何拆分"><input maxLength={300} value={instruction} disabled={!!busy}
        placeholder="可选，例如「内侧为亚乙基，外侧为甲氧基」"
        onChange={e=>change(setInstruction,e.target.value)}/></Field>
    </ComparisonControls>
    {error&&<p className="field-error" role="alert">{error}</p>}
    {comparison&&<ComparedFragments context={{labels:trial.result.site_labels,families:trial.result.families,records}}
      plans={comparison.trials.filter(t=>t.passed)} selected={option?.trial} choose={choose}/>}
    {proposal&&<>
      <details><summary>候选涉及 {ids.length} 条，查看对应拆分方式</summary>
        {proposal.picks.map(p=><p key={p.family+'-'+p.option}>
          第 {Number(p.family.slice(1))} 类，拆分方式 {Number(p.option.slice(1))} · {p.ids.join('、')}
        </p>)}
      </details>
      <button type="button" className="button secondary small" disabled={!!busy}
        onClick={()=>onPick(proposal)}>填入方案 {option.trial} 的 {ids.length} 条选择</button>
      <p>确认保存前仍可逐条调整。</p>
    </>}
  </section>
}

function sameChoices(left, right) {
  const same = (a,b)=>{
    if (a.length!==b.length) return false
    const values = new Set(b)
    return a.every(id=>values.has(id))
  }
  const current = new Map(left.individual)
  return JSON.stringify(left.fragment_picks||[])===JSON.stringify(right.fragment_picks||[]) &&
    JSON.stringify(left.fragment_redo||[])===JSON.stringify(right.fragment_redo||[]) &&
    JSON.stringify(left.batches||[])===JSON.stringify(right.batches||[]) &&
    same(left.learned_ids||[],right.learned_ids||[]) && left.position===right.position && same(left.excluded_ids,right.excluded_ids) &&
    same(left.undo_ids,right.undo_ids) && current.size===right.individual.length &&
    right.individual.every(([id,option])=>current.get(id)===option)
}

function focusSection(ref,block='center') {
  ref.current?.focus({preventScroll:true})
  ref.current?.scrollIntoView({block})
}

function RematchNotice({previous,remaining,protectedIds,taught}) {
  const waiting=new Set(previous.waitingIds)
  const fresh=[...remaining].filter(id=>!waiting.has(id))
  const ids=[['上轮选择未套用',previous.chosenIds||[]],['本次从原稿沿用',[...taught.keys()]],
    ['原稿保护',protectedIds],['新增待选',fresh]]
  return <details className="drawing-summary rematch-notice">
    <summary>已重新匹配 · 旧选择不自动套用 · 新增待选 {fresh.length} 条 · 原稿保护 {protectedIds.length} 条</summary>
    {ids.map(([label,rows])=>rows.length>0&&<p key={label}>{label}（{rows.length}） {rows.join('、')}</p>)}
    <p>请按新图核对切口。原稿是否沿用以保存前核验为准。</p>
  </details>
}

export function DrawingResults({root,previous,trial, onEdit, records, formulas=[], path, expectedHead, onSaved, busy, setBusy, error, setError, retryCore, retryNetwork, scratch, saveProgress, progress, actor}) {
  const firstDraft=!!actor&&!expectedHead
  const {jobId, result} = trial
  const network=result.network
  const [networkFocus,setNetworkFocus]=useState(network?.blocked?0:null)
  const {auto_ids:auto, protected_ids:protectedIds, pending, families, undoable_ids:undoable=[]} = result
  const invalid=records.filter(row=>row.problems?.length)
  const unmatched=pending.filter(row=>row.code!=='invalid_input')
  const positions = result.position_choices || []
  const resume = trial.restored
  const fragments = useFragments(path,jobId,expectedHead,trial.instruction,resume,families.length>0||(!network?.blocked&&unmatched.length>0))
  const evidence=useMemo(()=>evidenceTasks(records,pending,fragments.book?.issues||[]),[records,pending,fragments.book])
  const overview=useRef(null),unmatchedSection=useRef(null),invalidSection=useRef(null),networkSection=useRef(null)
  const [reasonFocus,setReasonFocus]=useState(null)
  function openPending(category=''){
    setReasonFocus({category})
    reveal(unmatchedSection)
  }
  const pendingCounts=new Map()
  for(const item of unmatched){
    const kind=pendingCategory(item.code)
    pendingCounts.set(kind,(pendingCounts.get(kind)||0)+1)
  }
  function reveal(ref){
    if(!ref.current)return
    ref.current.open=true
    requestAnimationFrame(()=>focusSection({current:ref.current?.querySelector('summary')}))
  }
  function backToPreview(){
    overview.current?.focus({preventScroll:true})
    overview.current?.scrollIntoView({block:'start'})
  }
  const mapCache=useMemo(()=>new Map(),[jobId])
  const [site,setSite]=useState('')
  const [group,focusGroup]=useState([])
  function filterSite(value){
    setNetworkFocus(null)
    setSite(value)
    if(value)fragments.setOpen(true)
  }
  const [position,setPosition] = useState(resume?.position||'')
  const [batches,setBatches] = useState(()=>resume?.batches||[])
  const [learned,setLearned] = useState(()=>new Set(resume?.learned_ids))
  const lessonAnchor = useRef(null)
  const [redo,setRedo] = useState([])
  const plans = useMemo(()=>new Map(result.batch_cuts?.plans.map(p=>[p.id,p])),[result])
  const taught = useMemo(()=>initialChoices(families),[families])
  const [initial] = useState(()=>{
    const selected = new Map(taught)
    for (const pick of trial.report?.selections||[]) {
      for (const id of pick.ids) selected.set(id,pick.option)
    }
    return selected
  })
  const [individual,setIndividual] = useState(()=>resume?new Map(resume.individual):initial)
  // Remember the exact cuts a human demonstrated. A restored choice or a
  // batch suggestion only becomes a new lesson after a direct selection.
  const [examples,setExamples] = useState(()=>new Map(resume ? [] :
    undoable.filter(id=>taught.has(id)&&!result.previous_batch_ids?.includes(id)).map(id=>[id,{option:taught.get(id),previous:true}])))
  const [lookup,setLookup]=useState(false)
  const [expanded,setExpanded] = useState(false)
  const [classic,setClassic]=useState(false)
  const [formulaOpen,setFormulaOpen]=useState(false)
  const switchable=!!fragments.book?.fragments.length
  const focused=switchable&&!classic&&fragments.open
  const [excluded,setExcluded] = useState(()=>new Set(resume?.excluded_ids||result.excluded_ids))
  const [undo,setUndo] = useState(()=>new Set(resume?.undo_ids))
  const [lock,setLock] = useState(false)
  const byId = useMemo(()=>new Map(records.map(row=>[row.id,row])),[records])
  const available = id => !excluded.has(id)&&!undo.has(id)
  const rule = positions.find(p=>p.id===position)
  const batchIds=new Set(batches.flatMap(b=>b.ids.filter(id=>plans.get(b.strategy)?.options_by_id[id])))
  const matching = p => Object.keys(p.options_by_id).filter(id=>
    available(id)&&!individual.has(id)&&!fragments.reserved.has(id)&&!batchIds.has(id))
  const excludedIds = [...excluded].filter(id=>!undo.has(id))
  // Share the same precedence rules between rendering and a one-click preflight.
  // Individual decisions (including a deliberate deferral) always win.
  function resolvePosition(selected) {
    const affected = selected ? matching(selected) : []
    const choices = new Map(affected.map(id=>[id,selected.options_by_id[id]]))
    for(const [id,option] of fragments.options)choices.set(id,option)
    const active = []
    for (const {strategy,ids} of batches) {
      const plan=plans.get(strategy)
      const applied=ids.filter(id=>available(id)&&!individual.has(id)&&!fragments.reserved.has(id)&&!choices.has(id)&&plan?.options_by_id[id])
      if(applied.length)active.push({strategy,ids:applied})
      for(const id of applied)choices.set(id,plan.options_by_id[id])
    }
    for (const [id,option] of individual) {
      if (option) choices.set(id,option)
    }
    const selections = []
    for (const family of families) {
      for (const option of family.options) {
        const ids = family.ids.filter(id=>available(id)&&choices.get(id)===option.key)
        if (ids.length) selections.push({family:family.key,option:option.key,ids})
      }
    }
    const manual = selections.reduce((sum,item)=>sum+item.ids.length,0)
    const selection = {selections,excluded_ids:excludedIds,undo_ids:[...undo],lock:lock&&manual>0,instruction:trial.instruction}
    if(affected.length)selection.position_pick={strategy:selected.id,ids:affected}
    if(fragments.active)selection.fragment_picks=fragments.picks
    if(active.length)selection.batches=active
    const applied=[...learned].filter(available)
    if(applied.length)selection.learned_ids=applied
    return {affected,choices,manual,count:auto.filter(available).length+manual,selection}
  }
  const {affected,choices,manual,count,selection}=resolvePosition(rule)
  const {selections}=selection
  const heldBack = [...individual].filter(([id,value])=>!value&&available(id)).map(([id])=>id)
  const undecided = id=>available(id)&&!choices.has(id)&&!individual.has(id)
  const remaining = new Set(families.flatMap(f=>f.ids.filter(undecided)))
  const [showCompleted,setShowCompleted]=useState(false)
  const {origins,samples,counts,batched:batchCount}=selectionOrigins(selection,fragments.options,examples,taught,!!resume)
  const reused=counts.get('原式沿用')||0
  const adjusted=counts.get('本轮手选')||0
  const compact=families.length>8
  // For a small set keep the selected fragments and their adjustment controls visible.
  const collapse=compact||affected.length>0||fragments.active||selection.batches?.length>0
  const complete=collapse&&batchCount>0&&!remaining.size&&!error&&!heldBack.length
  const released = result.excluded_ids.filter(id=>!excluded.has(id)&&!undo.has(id))
  const suggestions = new Map()
  for (const {id,suggested_core:core} of pending) {
    if (core) suggestions.set(core,[...(suggestions.get(core)||[]),id])
  }
  const historical = new Set([...undoable,...result.excluded_ids])
  const untouched = id=>available(id)&&!historical.has(id)&&!individual.has(id)&&!choices.has(id)&&!fragments.reserved.has(id)
  const menu = []
  if (positions.length>=2 && Object.keys(positions[0].options_by_id).some(id=>
    untouched(id)&&positions.every(p=>Object.hasOwn(p.options_by_id,id)))) {
    menu.push({key:'',label:'跨类比较共同位置'})
  }
  families.forEach((f,i)=>{
    if (!result.positions&&f.options.length>=2&&!f.alignments&&f.ids.some(untouched)
        &&f.options[0].assignments[f.ids[0]].some(term=>/^R\d+=/.test(term))) {
      menu.push({key:f.key,label:'第 '+(i+1)+' 类 · '+f.ids.filter(untouched).length+' 条未选'})
    }
  })
  const base = {expected_head:expectedHead,job_id:jobId,selections,excluded_ids:excludedIds,
    undo_ids:[...undo],held_ids:[...new Set([...individual.keys(),...fragments.reserved])],
    batches:selection.batches,learned_ids:selection.learned_ids,position_pick:selection.position_pick,fragment_picks:selection.fragment_picks}
  const unchanged = !fragments.active&&!resume&&individual===initial&&!position&&!batches.length&&!undo.size&&!lock&&
    excluded.size===result.excluded_ids.length&&result.excluded_ids.every(k=>excluded.has(k))
  const reportSummary=unchanged&&trial.report?.drawing_summary
  const rows=previewRows(records,{auto,protectedIds,excluded,undo,individual,choices,remaining,pending,
    summary:reportSummary||null,linked:fragments.reserved})
  const retainedOnly=reportSummary&&unmatched.length>0&&reportSummary.retained===unmatched.length&&
    reportSummary.applied+reportSummary.retained===records.length&&
    reportSummary.rows.filter(r=>r.status==='unmatched'&&r.retained.length).length===unmatched.length
  const demonstrated = manual>0 && selections.every(p=>p.ids.every(id=>samples.get(id)===p.option&&!result.previous_batch_ids?.includes(id)))
  const focus = demonstrated && !undo.size && !lock && !position && !trial.instruction && menu.find(m=>m.key)?.key
  const context = {labels:result.site_labels,families,records:byId}
  const adviceAnchor = useRef(null)
  const teachingAnchor = useRef(null)
  const batchAnchor = useRef(null)
  const demonstrations = [...samples].filter(([id])=>!result.previous_batch_ids?.includes(id))
  const eligible = new Set([...(result.cut_ids||[]),...(result.reviewed_cut_ids||[])])
  const lessonIds=demonstrations.map(([id])=>id)
  const canLearn = !result.positions&&!lock&&[...remaining].some(id=>eligible.has(id)&&untouched(id))
  const hasBatchExamples = demonstrations.length>0 && [...plans.values()].some(p=>
    demonstrations.every(([id,key])=>p.options_by_id[id]===key)&&Object.keys(p.options_by_id).some(untouched))
  const transfer = useTeaching(path,focus?JSON.stringify({...base,family:focus,propagate:true}):'')
  const missing = !expectedHead&&unchanged&&trial.report?.missing_site
  const [discardedAdvice,setDiscardedAdvice] = useState(false)
  useEffect(()=>{
    if (unchanged) return
    setDiscardedAdvice(true)
    if (trial.advice?.pending) trial.advice.discard()
  },[unchanged,trial.advice])
  const advice = unchanged&&!discardedAdvice ? trial.advice : null
  const single = suggestedCut(advice)
  const suggestedCount = (advice?.combined || single)?.ids.length
  const partial=firstDraft&&remaining.size>0
  const guided=actor&&focused
  const draftLabel=guided?(count<records.length?'建待核对稿（'+count+' 条）':'建稿并核对取代基'):count<records.length?'批量提取取代基并建稿（'+count+' 条）':'批量提取取代基并建稿'
  const ready = !partial&&unchanged&&trial.report?.preview_id
  const [resumeAt,setResumeAt]=useState(null)
  const [singleId,setSingleId]=useState('')
  const singleFamily=useMemo(()=>{
    const family=singleId&&families.find(f=>f.ids.includes(singleId))
    return family?{...family,ids:[singleId]}:null
  },[singleId,families])
  function reviewAt(id,single=false){
    setShowCompleted(true)
    setTool(single?'':'family')
    setSingleId(single?id:'')
    setResumeAt({id})
  }
  function continueChoices(){
    setSingleId('')
    closePreview()
    setResumeAt({id:remaining.values().next().value})
  }
  const draft = useMemo(()=>({
    expected_head:expectedHead,job_id:jobId,instruction:trial.instruction,
    individual:[...individual],position,excluded_ids:[...excluded],undo_ids:[...undo],
    ...(batches.length?{batches}:{}),...(learned.size?{learned_ids:[...learned]}:{}),
    ...(fragments.active?{fragment_picks:fragments.picks}:{}),
    ...(fragments.redo.length?{fragment_redo:fragments.redo}:{}),
  }),[expectedHead,jobId,trial.instruction,individual,position,excluded,undo,batches,learned,fragments.picks,fragments.redo])
  // Opening a result, or restoring a saved draft, should not trigger a discard warning.
  const fromScratch = !!resume && (resume===scratch?.draft || !!resume.fromScratch)
  const baseline = fromScratch && scratch?.draft || {
    individual:[...initial],position:'',excluded_ids:result.excluded_ids,undo_ids:[],
  }
  const dirty = (lock && manual>0) || !sameChoices(draft,baseline)
  useLayoutEffect(()=>{
    progress.current = {draft,fromScratch,dirty,changed:!unchanged,waiting:remaining.size,selectedCount:count,
      waitingIds:[...remaining],chosenIds:[...choices.keys()]}
  },[progress,draft,fromScratch,dirty,unchanged,remaining.size,count,jobId])

  function applyCompared({picks,choice}) {
    // Keep a shared position switchable. Never extend the server's picks to an
    // extra row, such as a previous teaching or an individually cleared decision.
    const shared = positions.find(p=>p.id===choice)
    const proposed = new Map()
    for(const p of picks) {
      const family=families.find(f=>f.key===p.family)
      const option=family?.options.find(o=>o.key===p.option)
      if(!option||!p.ids.length||p.ids.some(id=>!family.ids.includes(id)||!Object.hasOwn(option.assignments,id)||proposed.has(id))
          ||new Set(p.ids).size!==p.ids.length) {
        setError('建议与当前候选不符，请按原有候选核对。已选结果保持不变。')
        return false
      }
      for(const id of p.ids)proposed.set(id,p.option)
    }
    fragments.forgetRedo([...proposed.keys()].filter(untouched))
    if (shared && matching(shared).length===proposed.size &&
        matching(shared).every(id=>proposed.get(id)===shared.options_by_id[id])) {
      setPosition(shared.id)
      setError('')
      return true
    }
    const next = new Map(individual)
    const lessons = new Map(examples)
    for (const pick of picks) {
      for (const id of pick.ids) {
        if (!untouched(id)) continue
        next.set(id,pick.option)
        lessons.delete(id)
      }
    }
    setExamples(lessons)
    setIndividual(next)
    setError('')
    return true
  }

  function fillLesson(plan) {
    // Store the source separately. Editing a filled row converts only that row to a human decision.
    const ids=plan.ids.filter(untouched)
    if (ids.length!==plan.ids.length) return
    const proposed=new Set(plan.picks.flatMap(p=>p.ids))
    if(ids.length!==proposed.size||ids.some(id=>!proposed.has(id))||!applyCompared(plan))return
    setLearned(new Set([...learned,...ids]))
    if(lessonAnchor.current)lessonAnchor.current.open=false
    setShowCompleted(false)
    const unresolved=[...remaining].find(id=>!ids.includes(id))
    if(unresolved)reviewAt(unresolved)
  }

  function undoLesson(){
    const next=new Map(individual)
    for(const id of learned)next.delete(id)
    setLearned(new Set())
    setIndividual(next)
    setError('')
  }

  function choose(ids,option) {
    if(ids.length>1&&fragments.active&&ids.some(id=>fragments.reserved.has(id)||individual.has(id))) {
      setError('已有片段选择或单独调整。请按编号单独改选，或仅应用于未选的编号。')
      return
    }
    fragments.detach(ids)
    const keep=new Set(learned)
    const next = new Map(individual)
    const lessons = new Map(examples)
    for (const id of ids) {
      if (!available(id)) continue
      // Explicitly clearing a row also holds it back from future shared actions.
      keep.delete(id)
      next.set(id,option || '')
      if (option) lessons.set(id,{option})
      else lessons.delete(id)
    }
    setExamples(lessons)
    setIndividual(next)
    setLearned(keep)
    setError('')
  }
  function exclude(id) {
    fragments.detach([id])
    setExcluded(toggle(excluded,id))
    setError('')
  }

  const {preview,closePreview,conflict,useLimited,setUseLimited,chosenPlan,saveError,check,save} = useDrawingSave({
    root,path,expectedHead,jobId,ready,busy,setBusy,setError,selection,
    onSaved:response=>onSaved(response,{openDocument}),
  })
  const positionPanel=!!actor&&positions.length>0
  const summary=chosenPlan?.drawing_summary
  // The old formula can still reconstruct every input even if very few rows
  // use the new split. Only the confirmed server plan can authorize this shortcut.
  const openDocument=(positionPanel&&affected.length>0||actor&&selection.batches?.length>0)&&summary?.total===records.length&&
    summary.applied===summary.total&&summary.verified===summary.total&&
    !summary.retained&&chosenPlan.scope_covered===summary.total
  function selectPosition(value) {
    if(busy||fragments.invalid)return
    const applying=positions.find(p=>p.id===value)
    if(applying)fragments.forgetRedo(matching(applying))
    setPosition(value)
    setError('')
    if(!positionPanel||!value)return
    const next=resolvePosition(positions.find(p=>p.id===value))
    if(next.affected.length&&next.count===records.length)check(null,next.selection)
  }
  const saveLabel=openDocument
    ? (useLimited?'确认限定组合并查看正文':firstDraft?'创建基础稿并查看正文':'确认保存并查看正文')
    : useLimited?(firstDraft&&count<records.length?'按 '+count+' 条限定组合并建稿':'确认按已列组合保存')
    : firstDraft?draftLabel:chosenPlan?.formula_view?.groups.length>1&&chosenPlan.formula_view.before.count!==chosenPlan.formula_view.groups.length?'按 '+chosenPlan.formula_view.groups.length+' 式保存':guided?'保存新版本':'确认保存新版本'

  const inspectLabel=ready&&!error?'查看保存影响':error?'重新检查':
    !expectedHead&&unchanged&&trial.report?.refinements?.length?'检查当前 '+count+' 条':
    !guided||!count?'检查保存影响':remaining.size||firstDraft&&count<records.length?'保存部分稿…':'核验并查看保存影响'
  const owners=new Map()
  for(const g of formulas)for(const id of Object.keys(g.assignments||{}))owners.set(id,[...(owners.get(id)||[]),g.name])
  const familyProps={rings:result.rings,previous:owners,labels:result.site_labels,records:byId,choices,excluded,undo,untouched,remaining,
    onChoose:choose,onExclude:exclude,resumeAt,setResumeAt}
  const shared=<SharedDecisions items={trial.report?.shared} {...{untouched,choices,available,unchanged,transfer}} onPick={applyCompared}/>
  const sharedCount=new Set(trial.report?.shared?.flatMap(q=>q.ids.filter(untouched))).size
  const batchActions=[sharedCount?'共同归属 '+sharedCount+' 条':'',positions.length&&!positionPanel?'按位置选择':'',
    menu.length?'比较取代基提取方式':''].filter(Boolean).join(' · ')
  const positionAnchor=useRef(null),familyAnchor=useRef(null),extraAnchor=useRef(null)
  const [tool,setTool]=useState('')
  const positionCount=new Set(positions.flatMap(matching)).size
  const canBatch=[...plans.values()].some(p=>Object.keys(p.options_by_id).some(untouched))
  function visitTool(key){
    setTool(key)
    if(key==='family'){
      setSingleId('')
      setShowCompleted(true)
    }
    const ref={position:positionAnchor,family:familyAnchor,batch:batchAnchor,extra:extraAnchor,lesson:lessonAnchor}[key]
    if(ref){
      requestAnimationFrame(()=>{
        const el=ref?.current
        if(!el)return
        const container=el.closest('details')
        if(container)container.open=true
        focusSection({current:el.matches('details')?el.querySelector('summary'):el},'start')
      })
    }
  }
  function returnLink(key){
    return focused&&tool===key&&<button type="button" className="text-button preview-return"
      onClick={()=>{
        if(key==='lesson'&&lessonAnchor.current)lessonAnchor.current.open=false
        setTool('')
        backToPreview()
      }}>返回片段确认</button>
  }
  const tools=focused&&<>
    {positionCount>0&&<button type="button" className="preview-position" onClick={()=>visitTool('position')}>
      {affected.length?'查看位置批选 · 已选 '+affected.length+' 条':'按位置统一选择 · 预览 '+positionCount+' 条'}</button>}
    {(canLearn||canBatch||families.length>0||compact&&batchActions)&&
      <select aria-label="其他批量方式和逐类核对" className="preview-tool" value="" onChange={e=>visitTool(e.target.value)}>
        <option value="" disabled>{canLearn?'示范与逐类核对':canBatch?'整批与逐类核对':'逐类核对与比较'}</option>
        {canLearn&&<option value="lesson">用示范或要求批量拆分</option>}
        {canBatch&&<option value="batch">比较整批切法</option>}
        {!!families.length&&<option value="family">逐类比较整套取值</option>}
        {compact&&batchActions&&<option value="extra">{batchActions}</option>}
      </select>}
  </>
  const positionChoices=positions.length>0&&<div ref={positionAnchor} tabIndex={-1} className={positionPanel?'drawing-position-panel':'drawing-family'}>
        {returnLink('position')}
        <PositionChoices {...{positions,position,matching,individual,available}} preselected={individual===initial}
          prominent={positionPanel} onChange={selectPosition}/>
        {!positionPanel&&affected.length>0&&<strong>按此位置选择 {affected.length} 条</strong>}
        {individual!==taught&&(individual.size>0||taught.size>0)&&<button className="text-button" type="button"
          onClick={()=>{setIndividual(taught);setExamples(new Map());setLearned(new Set());setError('')}}>
          {individual===initial?'撤销本轮预选，保留上次的拆分示例':'撤销本次逐类和逐条调整'}
        </button>}
      </div>
  const batch=<>
      {!positionPanel&&positionChoices}
      {!!menu.length&&<DrawingComparison key={JSON.stringify(base)} records={byId} {...{path,trial,base,menu,busy,setBusy}}
        onPick={applyCompared}/>}
  </>
  const review=unchanged&&<DrawingReview compact={compact} context={context} report={trial.report} advice={busy&&advice?.pending?null:advice} single={single} anchor={adviceAnchor}
        onPick={applyCompared} onScope={check}/>
  return <>
    <section className={'drawing-results'+(compact?' drawing-many':'')+(focused?' preview-tasks':'')} aria-label="匹配结果">
      {!!result.pins?.length&&<p role="status">确认保存时，将为本次采用的分子锁定 {result.pins.length} 处骨架。</p>}
      <div ref={overview} tabIndex={-1} className={'drawing-sample drawing-overview'+(expanded?' expanded':'')}>
        <div className="drawing-core" hidden={focused&&compact&&!formulaOpen}>
          <MapCache.Provider value={mapCache}>
            <FormulaMap formula={result} active={network?.groups[networkFocus]?.sites||(fragments.open&&group.length?group:site?[site]:[])}
              onSelect={filterSite} expanded={expanded} onExpand={()=>setExpanded(!expanded)}/>
          </MapCache.Provider>
        </div>
        <div>
          <div className="drawing-totals" role="status">
            {remaining.size>0&&<strong>待选拆分方式 {remaining.size} 条</strong>}
            {network?.blocked?<button type="button" className="text-button preview-risk" onClick={()=>reveal(networkSection)}>
              通式待检查 · 影响 {unmatched.length} 条</button>:retainedOnly?
              <button type="button" className="text-button" onClick={()=>reveal(unmatchedSection)}>{reportSummary.applied} 条用新式 · {reportSummary.retained} 条沿用原式</button>:
              [...pendingCounts].map(([label,n])=><button key={label} type="button" className="text-button preview-risk"
                onClick={()=>openPending(label)}>{label} {n} 条</button>)}
            {invalid.length>0&&<button type="button" className="text-button preview-risk" onClick={()=>reveal(invalidSection)}>导入异常 {invalid.length} 条</button>}
            {count>0&&!(unchanged&&trial.report?.drawing_summary)&&<strong>本图已选 {count} / {records.length} 条{complete&&!ready&&'，待核验'}</strong>}
            {batchCount>0&&<span>批选 {batchCount} 条{reused>0&&' · 沿用 '+reused+' 条'}{adjusted>0&&' · 单独调整 '+adjusted+' 条'}</span>}
            {!retainedOnly&&count>manual&&<span>自动匹配 {count-manual} 条</span>}
            {auto.length>0&&<button type="button" className="text-button" aria-expanded={lookup}
              onClick={()=>setLookup(!lookup)}>{lookup?'收起编号查询':'按编号查看'}</button>}
            {!!protectedIds.length&&<span>受保护 {protectedIds.length} 条</span>}
            {!!heldBack.length&&<span>暂不采用 {heldBack.length} 条</span>}
          </div>
          {focused&&compact&&<button type="button" className="text-button" aria-expanded={formulaOpen}
            onClick={()=>setFormulaOpen(!formulaOpen)}>{formulaOpen?'收起通式':'查看通式'}</button>}
          <Destinations {...{rows,origins,counts}}/>
          {unchanged&&trial.report?.drawing_summary&&<DrawingSummary summary={trial.report.drawing_summary} combined={retainedOnly}/>}
          {compact&&review&&focused&&!advice&&!trial.report?.preflight?.preference_review&&!trial.report?.preflight?.blocked_reasons?.length?
            <details className="preview-check"><summary>自动检查与覆盖范围
              {trial.report?.questions?.some(q=>q.reason?.includes('试算上限'))&&<span className="drawing-pending"> · 辅助比较未完成</span>}
              {trial.report?.preflight?.risks?.length>0&&' · '+trial.report.preflight.risks.length+' 项影响'}
            </summary>{review}</details>:compact&&review}
          {trial.instruction&&<p>本次偏好 · {trial.instruction}</p>}
          {!unchanged&&!complete&&<p>已修改，需重新核验。</p>}
          {!!released.length&&<p>已取消排除 {released.length} 条。没有选定拆分方式的编号仍待核对。</p>}
          {!!excludedIds.length && <p>已排除 {excludedIds.length} 条，保存后保留为例外。</p>}
        </div>
      </div>
      {lookup&&auto.length>0&&<AutomaticMatches rings={result.rings} variants={result.stereo_rings} previous={owners} labels={result.site_labels} assignments={result.auto} records={byId} ids={auto}
        excluded={excluded} undo={undo} onExclude={exclude}/>}
      {positionPanel&&expectedHead&&positionChoices}
      <MapCache.Provider value={mapCache}>
        <FragmentChoices tools={tools} issues={evidence.other} onProblems={unmatched.length?()=>openPending():null} focused={focused} remaining={remaining} records={byId} choices={choices} site={site} onSite={filterSite} focusGroup={focusGroup} model={fragments} busy={!!busy} canReview={id=>families.some(f=>f.ids.includes(id))} changed={()=>{
          setSingleId('');setError('');closePreview();setShowCompleted(false)
        }} held={id=>excluded.has(id)?'excluded':undo.has(id)?'undo':
          individual.has(id)?(!individual.get(id)?'held':origins.get(id)==='本轮手选'?'manual':
            origins.get(id)==='原式沿用'?'previous':'adopted'):
          choices.has(id)&&!fragments.reserved.has(id)?'adopted':''}
          onReview={reviewAt} onSingle={id=>reviewAt(id,true)}/>
      </MapCache.Provider>
      {network&&<NetworkCheck anchor={networkSection} onEdit={onEdit} onBack={backToPreview} check={network} active={networkFocus}
        focus={value=>{setNetworkFocus(value);if(value!=null)setFormulaOpen(true)}}
        enabled={unchanged&&trial.report?.network_ai} failed={!auto.length&&!families.length}
        path={path} jobId={jobId} expectedHead={expectedHead} retry={unchanged&&retryNetwork}/>}
      {!!learned.size&&<div className="form-strip" role="status">
        <strong>按规则已填 {selection.learned_ids?.length||0} 条</strong>
        <button type="button" className="text-button" onClick={undoLesson}>撤销批填，保留手选</button>
      </div>}
      {canLearn&&<DrawingLesson path={path} base={base} context={context} examples={lessonIds}
        back={returnLink('lesson')} canAsk={trial.report?.lesson_ai} setBusy={setBusy} initial={trial.instruction} onApply={fillLesson} anchor={lessonAnchor}/>}
      {result.positions&&<AttachmentResults {...{result,choices,available}}/>}
      {positionPanel&&!expectedHead&&positionChoices}
      {!!plans.size&&<BatchCutPlans back={returnLink('batch')} {...{plans,path,expectedHead,jobId,busy,untouched,remaining,batches,redo,available,choices}}
        data={result.batch_cuts} active={selection.batches||[]} examples={demonstrations} anchor={batchAnchor}
        onChange={(next,stack)=>{
          if(next.length>batches.length){
            const applied=new Set(next.at(-1).ids)
            fragments.forgetRedo(applied)
            const unresolved=[...remaining].find(id=>!applied.has(id))
            if(unresolved)reviewAt(unresolved)
          }
          setShowCompleted(false);setBatches(next);setRedo(stack);setError('')
        }}
        onReview={reviewAt}/>}
      {previous&&previous.draft.job_id!==jobId&&<RematchNotice previous={previous}
        remaining={remaining} protectedIds={protectedIds} taught={taught}/>}
      {resume&&<p role="status">{resume.local?'已恢复本轮手选和例外，请重新检查。':'已恢复暂存的偏好和选择。锁定分配结果、模型授权与保存确认需重新操作。'}</p>}
      {trial.fallback&&<p role="status">{trial.fallback}</p>}
      {!compact&&review}
      {!compact&&shared}
      <TeachingAdvice context={context} plan={transfer} onPick={fillLesson} anchor={teachingAnchor}/>
      {!expectedHead&&unchanged&&trial.report?.refinements?.map(item=><section className="drawing-review" key={item.turn}>
        <strong>建议改为 {item.label} · 可多匹配 {item.recovered_ids.length} 条（尚未采用）</strong>
        <Mol smiles={item.core} xSites={item.x_sites} monochrome alt={'局部调整 '+item.turn}/>
        <p>{item.reason}</p>
        <p>可新增 {item.recovered_ids.join('、')}，预计匹配 {item.after} / {records.length}。{item.remaining.length>0&&<>仍待处理 {item.remaining.join("、")}。</>}</p>
        <button className="button secondary small" type="button" onClick={()=>retryCore(item.core,true,item.atom_choices)}>试用 {item.label} 方案</button>
      </section>)}
      {missing&&<section className="drawing-review" aria-label="补位预览建议">
        <div className="drawing-sample">
          <Mol smiles={missing.core} xSites={missing.x_sites} monochrome alt={'补入 '+missing.label+' 的建议通式'}/>
          <div>
            <strong>建议补入 {missing.label}，可还原 {missing.after} / {records.length} 条</strong>
            <p>{missing.reason}</p>
            {missing.recovered_ids.length<=6
              ? <p>新增还原编号：{missing.recovered_ids.join('、')}</p>
              : <details><summary>新增还原编号（{missing.recovered_ids.length}）</summary>{missing.recovered_ids.join('、')}</details>}
            {missing.kind==='length'&&<details><summary>查看逐条链长</summary>
              {Object.entries(missing.lengths).map(([id,n])=><p key={id}>{id} · n = {n}{n===0?'（两端直接连接）':''}</p>)}
            </details>}
            <p>{missing.kind==='length'?'原有变量取值保持不变。':missing.kind==='atom' ? missing.label+' 可取 '+missing.atom_choices[missing.label].join(' 或 ')+'。'
              :auto.length>0&&<>原已还原的 {auto.length} 条在 {missing.label} 填氢（H）。</>}
              新增位点可能扩大权利要求覆盖范围，请复核组合限制。</p>
            <button className="button secondary small" type="button" onClick={()=>retryCore(missing.core,true,missing.atom_choices)}>补入 {missing.label} 重新预览</button>
          </div>
        </div>
      </section>}
      {unchanged&&[...suggestions].map(([core,ids])=><div className="drawing-review" key={core}>
        <div className="drawing-sample">
          <Mol smiles={core} monochrome alt="待确认立体构型"/>
          <div>
            <strong>有 {ids.length} 条输入标明了此构型</strong>
            <p>{ids.slice(0,6).join('、')}{ids.length>6?' 等':''}。当前通式未明确该构型，其他构型需另行核对。</p>
            <button className="button secondary small" type="button" onClick={()=>retryCore(core)}>按此构型重新预览</button>
          </div>
        </div>
      </div>)}
      {protectedIds.length>0&&<details className="drawing-list">
        <summary>受保护，保留原拆分结果（{protectedIds.length}）</summary>
        {protectedIds.join('、')}
        <p>已锁定的编号如需修改，请先在分子追溯中解锁。</p>
      </details>}
      {unmatched.length>0&&<MapCache.Provider value={mapCache}><PendingList reasonFocus={reasonFocus} anchor={unmatchedSection} formula={result} evidence={evidence.attached}
        onBack={backToPreview} onEdit={onEdit} onNetwork={network?()=>reveal(networkSection):null} records={byId} summary={trial.report?.drawing_summary} items={unmatched} retained={retainedOnly} blocked={network?.blocked}/></MapCache.Provider>}
      {invalid.length>0&&<details className="drawing-list" ref={invalidSection}>
        <summary>导入异常（{invalid.length}）</summary>
        <p>请在原表修正后，从输入清单重新导入。替换清单会使当前预览失效，请先保留已有决定。</p>
        {invalid.map(({id,line,problems,raw},i)=><p key={i}>第 {line} 行{id&&' · '+id} · {problems.map(k=>issueName[k]||k).join('、')}
          {raw&&<> · 原值 <code>{raw}</code></>}</p>)}
        <button type="button" className="text-button" onClick={backToPreview}>返回匹配预览</button>
      </details>}
      {undoable.length>0&&<details className="drawing-list">
        <summary>撤回上次的拆分示例并恢复原拆分结果{undo.size>0&&'（已选 '+undo.size+' 条）'}</summary>
        <div className="drawing-checks">{undoable.map(id=><label key={id}>
          <input type="checkbox" checked={undo.has(id)} onChange={()=>{fragments.detach([id]);setUndo(toggle(undo,id));setError('')}}/>
          撤回 {id}
        </label>)}</div>
      </details>}
      {!!heldBack.length&&<div className="drawing-family">
        <p>已明确暂不采用 {heldBack.length} 条，统一选择会跳过这些编号。</p>
        <button type="button" className="text-button" onClick={()=>{
          const next=new Map(individual)
          heldBack.forEach(id=>{ if (!taught.has(id)) next.delete(id); else next.set(id,taught.get(id)) })
          setIndividual(next)
          setError('')
        }}>取消暂不采用，恢复已有拆分示例和统一选择</button>
      </div>}
      {compact&&batchActions?<details ref={extraAnchor} className="drawing-batch-tools">
        <summary>{!positionPanel&&'批量处理　'}{batchActions}</summary>
        {returnLink('extra')}
        {shared}
        {batch}
      </details>:batch}
      {complete&&<button className="button secondary small" type="button" aria-expanded={showCompleted}
        onClick={()=>setShowCompleted(!showCompleted)}>{showCompleted?'收起已处理类别':'查看或调整例外'}</button>}
      {(!complete||showCompleted)&&!!families.length&&!singleFamily&&focused&&
        <div className="preview-family-heading" ref={familyAnchor} tabIndex={-1}>
          <strong>逐类比较整套取值</strong>　核对同一分子的不同拆分方式和差异位点。{returnLink('family')}
        </div>}
      {(!complete||showCompleted)&&(singleFamily?<section className="preview-single" aria-label="单独调整分子">
        <div><strong>只调整 {singleId}</strong>　其他编号保持原选择。
          <button type="button" className="text-button" onClick={()=>{setSingleId('');backToPreview()}}>返回片段确认</button>
        </div>
        <DrawingFamily {...familyProps} compact initiallyOpen singleOnly key={singleId}
          initialSample={singleId} family={singleFamily} onChoose={(_,option)=>choose([singleId],option)}/>
      </section>:compact?<FamilyReview families={families} {...familyProps}/>:
        families.map((family,index)=><DrawingFamily key={family.key} {...familyProps} {...{family,index}} initiallyOpen={index===0}/>))}
    </section>
    <div className="drawing-footer">
      {error&&<div role="alert" className="alert error">{error}{conflict&&<div>{conflict}</div>}</div>}
      <div>
        {count+undo.size>0&&(!unchanged||!trial.report?.drawing_summary||undo.size>0)&&<strong>拟采用 {count} 条{undo.size>0&&' · 撤回 '+undo.size+' 条'}</strong>}
        {count>0&&remaining.size>0&&<span className="drawing-pending">{remaining.size} 条待选，未计入本次采用{focused&&firstDraft?' · 现在保存将只建立部分稿':''}</span>}
        {!!suggestedCount&&<button type="button" className="text-button" onClick={()=>focusSection(adviceAnchor)}>
          查看建议 · {suggestedCount} 条
        </button>}
        {!busy&&!count&&!undo.size&&!suggestedCount&&<span>{remaining.size ? '请先选择拆分方式' : '尚未选用本图取值'}</span>}
        {canLearn&&!!lessonIds.length&&!transfer&&!hasBatchExamples?<button type="button" className="text-button" onClick={()=>visitTool('lesson')}>用 {lessonIds.length} 条示范批量拆分</button>:hasBatchExamples&&<button type="button" className="text-button" onClick={()=>visitTool('batch')}>查看符合示例的整批切法</button>}
        {transfer&&<button type="button" className="text-button" onClick={()=>focusSection(teachingAnchor)}>可按示例批量应用 {transfer.ids.length} 条 · 查看</button>}
        {manual>0&&<label className="check-inline" title="保存时保护这些编号的取代基归属。骨架锁定在通式编辑中单独设置。">
          <input type="checkbox" checked={lock} onChange={e=>{setLock(e.target.checked);setError('')}}/>
          锁定本次选择的 {manual} 条分配结果
        </label>}
      </div>
      <div className="chips">
        {switchable&&<button type="button" className="text-button" title="只切换布局，保留本轮选择"
          onClick={()=>setClassic(!classic)}>{classic?'使用紧凑布局':'切换原布局'}</button>}
        {scratch&&<button type="button" className="button secondary" onClick={()=>saveProgress(progress.current)}
          title="只暂存到当前账号和基础稿，不提交版本，不锁定分配结果或保存模型授权">暂存并退出</button>}

        <button type="button" className={'button '+((ready||focused&&remaining.size)&&!error?'secondary':'primary')}
          title={focused&&remaining.size?'检查部分稿，未选行不会按本通式采用':undefined}
          disabled={fragments.invalid||(!count&&!undo.size&&(!expectedHead||(!excludedIds.length&&!released.length)))} onClick={()=>check()}>{inspectLabel}</button>
        {ready&&!preview&&!error&&<button type="button" className="button primary" onClick={()=>save(true)}>
          {firstDraft?draftLabel:actor?'确认保存新版本':'确认保存拆分结果'}</button>}
      </div>
    </div>
    {preview&&<DecisionDialog title="批量提取取代基" className="drawing-confirm" busy={!!busy} pending={busy} onBack={()=>closePreview()}>
      <div className="core-options"><section>
        {actor&&<strong className="drawing-intent">{partial||firstDraft&&count<records.length
          ?'将建立待核对稿，未采用的编号仍保留在清单中。'
          :firstDraft?'将创建基础稿':'将另存新版本，保留原稿'}
          {!(firstDraft&&count<records.length)&&(openDocument?'，保存后查看正文。':'，保存后核对取代基。')}</strong>}
        {!!chosenPlan.pinned_count&&<strong>同时固定选中骨架 {chosenPlan.pinned_count} 处，后续改稿将核对其原子与连接。</strong>}
        {preview.strict.scope_label&&<strong>整批将改为{preview.strict.scope_label}</strong>}
        {!!preview.strict.released_ids?.length&&<p>取消排除 {preview.strict.released_ids.join('、')}</p>}
        <DrawingSummary summary={chosenPlan.drawing_summary||preview.strict.drawing_summary} plan={chosenPlan} heldBack={heldBack}/>
        <SaveImpact item={chosenPlan} drawing={!!preview.strict.drawing_summary} firstDraft={firstDraft}/>
        {preview.limited&&<div className="drawing-limits">
          <label className="check-inline"><input type="checkbox" checked={useLimited} disabled={!!busy||planBlocked(preview.limited)}
            onChange={event=>setUseLimited(event.target.checked)}/> 限制变量组合，仅保留清单中的搭配</label>
          {useLimited&&<strong role="status">清单外结构 {preview.limited.original_complete?'':'至少 '}{preview.limited.original_extras} → 0 个 · 限定后已核完</strong>}
          <details>
            <summary>查看组合限定原文</summary>
            <p>不限定时清单外结构{preview.strict.scope_complete?'':'至少 '}{preview.strict.extra_count} 个。
              限定后清单外结构为 0 个，各编号的取值不变。</p>
            {preview.limited.limit_paragraphs.map((item,i)=><p key={i}>{item.text}</p>)}
          </details>
        </div>}
        {affected.length>0&&<p>其中 {affected.length} 条按位置统一选择，{rule.title}。</p>}
        {(!firstDraft||!preview.strict.drawing_summary)&&!!preview.strict.applied_ids?.length && <details>
          <summary>本次采用的编号（{preview.strict.applied_ids.length}）</summary>
          {preview.strict.applied_ids.join('、')}
        </details>}
        {!!excludedIds.length && <details><summary>排除例外（{excludedIds.length}）</summary>{excludedIds.join('、')}</details>}
        {!!undo.size && <span>撤回上次的拆分示例并恢复原拆分结果 {[...undo].join('、')}</span>}
        {lock&&manual>0&&<strong>同时锁定 {manual} 条分配结果，含批量填入的编号。骨架锁定单独设置。</strong>}
        {saveError&&<span className="field-error" role="alert">{saveError}</span>}
      </section></div>
      <div className="modal-footer">
        {!partial&&<button type="button" className="button secondary" data-initial-focus disabled={!!busy} onClick={()=>closePreview()}>返回修改</button>}
        <button type="button" className={'button '+(partial?'secondary':'primary')} disabled={!!busy||planBlocked(chosenPlan)} onClick={()=>save()}>
          {busy?'正在保存…':saveLabel}
        </button>
        {partial&&<button type="button" className="button primary" data-initial-focus disabled={!!busy}
          onClick={continueChoices}>继续选择拆分方式（{remaining.size} 条）</button>}
      </div>
    </DecisionDialog>}
  </>
}

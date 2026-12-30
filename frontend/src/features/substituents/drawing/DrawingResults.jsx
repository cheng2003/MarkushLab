import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { PreviewText } from '../review/AssignmentFragment'
import {FormulaMap,MapCache} from './CutDiagram'
import { drawingSelection, sameChoices } from './drawingSelection'
import { comparisonAction } from './drawingDecisions'
import { useDrawingDecisions } from './useDrawingDecisions'
import { useDrawingSave } from './useDrawingSave'
import {keepLessonCredit,lessonProgress} from './lessonEffort'
import DrawingLesson from './DrawingLesson'
import BatchReview from '../../../components/BatchReview'
import BatchCutPlans from './BatchCutPlans'
import FragmentChoices from './FragmentChoices'
import './PreviewLayout.css'
import {previewRows,evidenceTasks,selectionOrigins,fragmentHolds} from './previewTasks'
import {originLabels, pendingCode, rowLabels} from './drawingStatus'
import { issueName } from '../../../services/api'
import { Field, Mol } from '../../../components/WorkbenchUi'
import { MoreActions } from '../../revisions/DraftAccess'
import { DecisionDialog, planBlocked, SaveImpact } from '../../revisions/RevisionSave'
import DrawingReview, { ComparedFragments, DrawingSummary, PositionChoices, SharedDecisions, TeachingAdvice, suggestedCut, useTeaching } from './DrawingReview'
import ComparisonControls, { useCutComparison } from './CutComparison'
import { AutomaticMatches, DrawingFamily, FamilyReview } from './DrawingFamilies'
import { AttachmentResults } from '../../structure-editor/AttachmentEditor'
import { NetworkCheck } from './NetworkCheck'
import PreferenceCoach from './PreferenceCoach'
import { usePreviewAgent } from './PreviewAgent'
import { EquivalentPathNotice, PendingList, ProbeEnabled } from './MatchDiagnosis'
import MatchGuide, { GuideContext } from './MatchGuide'

function Destinations({rows,origins,counts,reselected}) {
  const [filter,setFilter]=useState('')
  const [open,setOpen]=useState(false)
  const groups=new Map()
  for(const row of rows)groups.set(row.code,(groups.get(row.code)||0)+1)
  const chosen=groups.has(filter)?filter:''
  return <details className="preview-destinations" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>查看全部去向（{rows.length} 条）</summary>
    {open&&<div>
      {groups.size>1&&<label>筛选去向 <select value={rowLabels[chosen]||''} onChange={e=>setFilter(e.target.selectedOptions[0]?.dataset.code||'')}>
        <option value="">全部 {rows.length} 条</option>
        {[...groups].map(([code,n])=><option key={code} data-code={code} value={rowLabels[code]}>{rowLabels[code]} {n} 条</option>)}
      </select></label>}
      {!!counts.size&&<div className="preview-origins" aria-label="选择来源">{[...counts].map(([code,n])=>
        <span key={code}>{originLabels[code]} {n} 条</span>)}</div>}
      {rows.map((r,i)=>!chosen||chosen===r.code?<p key={i}>
        第 {r.line??'未知'} 行 · {r.id||'编号为空'} · {r.state}
        {r.code==='selected'&&origins.has(r.id)&&' · '+origins.get(r.id)}
        {reselected.has(r.id)&&' · 同值重选，保留原批选来源并记录本版人工确认'}
        {r.protected&&r.code!=='protected'&&' · 受保护'}
        {!!r.previous.length&&' · 沿用 '+r.previous.join('、')}
        {r.review&&' · 需复核'}{r.reason&&' · '+(issueName[r.reason]||r.reason)}
      </p>:null)}
    </div>}
  </details>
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
  const {decisions, dispatch, draft, taught, fragments} = useDrawingDecisions(
    path, expectedHead, trial, families.length > 0 || (!network?.blocked && unmatched.length > 0),
  )
  const {initial, individual, examples, excluded, undo, lock, position, batches, learned, redo} = decisions
  const evidence=useMemo(()=>evidenceTasks(records,pending,fragments.book?.issues||[]),[records,pending,fragments.book])
  const overview=useRef(null),unmatchedSection=useRef(null),invalidSection=useRef(null),networkSection=useRef(null)
  const [reasonFocus,setReasonFocus]=useState(null)
  function openPending(category=''){
    setReasonFocus({category})
    reveal(unmatchedSection)
  }
  const pendingCounts=new Map()
  let stereoPending = 0
  for(const item of unmatched){
    const kind=pendingCode(item.code)
    if (kind === 'ownership' && item.diagnosis?.kind === 'stereo_mapping') stereoPending++
    pendingCounts.set(kind,(pendingCounts.get(kind)||0)+1)
  }
  /** @type {Record<string,string>} */
  const reasons = {
    ...rowLabels,
    ownership: stereoPending === pendingCounts.get('ownership') ? '可还原，归属待核' : rowLabels.ownership,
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
  const lessonAnchor = useRef(null)
  const guideAnchor = useRef(null)
  const singleCheck = useRef(null)
  const plans = useMemo(()=>new Map(result.batch_cuts?.plans.map(p=>[p.id,p])),[result])
  const [lookup,setLookup]=useState(false)
  const [expanded,setExpanded] = useState(false)
  const [formulaOpen,setFormulaOpen]=useState(false)
  const fragmentBook = /** @type {import('./drawingTypes').FragmentBook | null} */ (fragments.book)
  const focused = fragments.open && !!fragmentBook?.fragments.length
  const byId = useMemo(()=>new Map(records.map(row=>[row.id,row])),[records])
  const rule = positions.find(p=>p.id===position)
  const { available, matching, excludedIds, resolvePosition } = drawingSelection({
    excluded, undo, individual, fragments, batches, plans, families, learned, auto, lock, examples, restored: !!resume,
    instruction: trial.instruction,
  })
  const {affected,choices,manual,count,selection}=resolvePosition(rule)
  const {selections}=selection
  const heldBack = [...individual].filter(([id,value])=>!value&&available(id)).map(([id])=>id)
  const undecided = id=>available(id)&&!choices.has(id)&&!individual.has(id)
  const remaining = new Set(families.flatMap(f=>f.ids.filter(undecided)))
  const [showCompleted,setShowCompleted]=useState(false)
  const {originCodes,origins,samples,counts,batched:batchCount}=selectionOrigins(selection,fragments.options,examples,taught,!!resume)
  const reused=counts.get('previous')||0
  const adjusted=counts.get('manual')||0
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
  // Do not let a suggestion consume any redo reservation. Without it a
  // position selection would silently grow when the suggestion is undone.
  const pendingRedo = new Set(decisions.fragments.redo.flatMap((pick) => pick.ids))
  /** @param {string} id */
  const canSuggest = (id) => untouched(id) && !pendingRedo.has(id)
  const base = {
    expected_head: expectedHead,
    job_id: jobId,
    selections,
    excluded_ids: excludedIds,
    undo_ids: [...undo],
    held_ids: [...new Set([...heldBack, ...fragments.reserved, ...pendingRedo])],
    manual_ids: selection.manual_ids,
    batches: selection.batches,
    learned_ids: selection.learned_ids,
    position_pick: selection.position_pick,
    fragment_picks: selection.fragment_picks,
  }
  const unchanged = !fragments.active&&!resume&&individual===initial&&!position&&!batches.length&&!undo.size&&!lock&&
    excluded.size===result.excluded_ids.length&&result.excluded_ids.every(k=>excluded.has(k))
  const reportSummary=unchanged&&trial.report?.drawing_summary
  const rows=previewRows(records,{auto,protectedIds,excluded,undo,individual,choices,remaining,pending,
    summary:reportSummary||null,linked:fragments.reserved})
  const reviewGroups=trial.report?.review
  // A basic matched / awaiting-choice partition repeats the counts and ID list.
  const repeatedGroups=focused&&reviewGroups?.next==='choose'&&!reviewGroups.limited&&
    !reviewGroups.focus&&!reviewGroups.comparison&&!reviewGroups.options?.length&&
    !reviewGroups.frameworks?.length&&!reviewGroups.skipped&&
    reviewGroups.groups.every(g=>['matched','ambiguous'].includes(g.kind))
  const retainedOnly=reportSummary&&unmatched.length>0&&reportSummary.retained===unmatched.length&&
    reportSummary.applied+reportSummary.retained===records.length&&
    reportSummary.rows.filter(r=>r.status==='unmatched'&&r.retained.length).length===unmatched.length
  const probeEnabled = React.useContext(ProbeEnabled)
  const [singleActions, setSingleActions] = useState(() => new Map())
  const candidates = [...samples].filter(([id])=>originCodes.get(id)==='manual')
  const demonstrations = candidates.filter(([id])=>examples.get(id)?.demonstrate)
  const demonstrated = manual>0 && demonstrations.length===manual
  const focus = demonstrated && !undo.size && !lock && !position && !trial.instruction && menu.find(m=>m.key)?.key
  const context = {labels:result.site_labels,families,records:byId}
  const adviceAnchor = useRef(null)
  const teachingAnchor = useRef(null)
  const batchAnchor = useRef(null)
  const eligible = new Set([...(result.cut_ids||[]),...(result.reviewed_cut_ids||[])])
  const lessonIds=demonstrations.map(([id])=>id)
  const lessonTargets = new Set([...remaining].filter((id) => eligible.has(id) && canSuggest(id)))
  const canLearn = !result.positions&&!lock&&lessonTargets.size>0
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
  function reviewAt(id,single=false,fromGuide=false){
    setShowCompleted(true)
    setTool(fromGuide?'guide':single?'':'family')
    setSingleId(single?id:'')
    setResumeAt({id})
  }
  function chooseSingle(_,option){
    choose([singleId], option, true)
    if(tool!=='guide')return
    // Only a direct click in the guided review can move focus, never a reply.
    requestAnimationFrame(()=>{
      if(!lessonAnchor.current)return
      if(option&&singleCheck.current){
        lessonAnchor.current.open=true
        focusSection(singleCheck)
      }else visitTool('lesson')
    })
  }
  function continueChoices(){
    if (route !== 'full') {
      closePreview()
      if (rows.some((row) => row.code === 'pending')) go('choose')
      else openLinked()
      return
    }
    setTool('family')
    setSingleId('')
    closePreview()
    setResumeAt({id:remaining.values().next().value})
  }
  // Opening a result, or restoring a saved draft, should not trigger a discard warning.
  const fromScratch = !!resume && (resume===scratch?.draft || !!resume.fromScratch)
  const baseline = fromScratch && scratch?.draft || {
    individual:[...initial],position:'',excluded_ids:result.excluded_ids,undo_ids:[],learned_ids:trial.report?.learned_ids,
  }
  const dirty = (lock && manual>0) || !sameChoices(draft,baseline)
  const pristineAdvice =
    unchanged ||
    (!dirty &&
      !initial.size &&
      !individual.size &&
      !examples.size &&
      !learned.size &&
      !lock &&
      !position &&
      !resume &&
      !batches.length &&
      !redo.length &&
      !undo.size &&
      !pendingRedo.size &&
      !fragments.active)
  const safeProbe =
    !trial.advice?.pending &&
    !dirty &&
    !busy &&
    !protectedIds.length &&
    !result.positions &&
    !result.pins?.length &&
    !fragments.invalid
  const allowProbe = unchanged && safeProbe
  const compactOverview =
    (focused && compact) || (!network?.blocked && unmatched.length > 0 && !remaining.size && !group.length)
  useLayoutEffect(()=>{
    progress.current = {draft,book:fragments.book,fromScratch,dirty,changed:!unchanged||!!draft.fragment_redo?.length,waiting:remaining.size,selectedCount:count,
      waitingIds:[...remaining],chosenIds:[...choices.keys()]}
  },[progress,draft,fragments.book,fromScratch,dirty,unchanged,remaining.size,count,jobId])

  function applyCompared(plan) {
    const action = comparisonAction(plan, {positions, families, matching, untouched})
    if (!action) {
      setError('建议与当前候选不符，请按原有候选核对。已选结果保持不变。')
      return false
    }
    dispatch(action)
    setError('')
    return true
  }

  const [attempt,setAttempt]=useState(null)
  useLayoutEffect(()=>{
    setAttempt(last=>keepLessonCredit(last,learned))
  },[learned])
  const progressReport=attempt&&attempt.job===jobId?lessonProgress(attempt,base):null
  function fillLesson(plan) {
    // Store the source separately. Editing a filled row converts only that row to a human decision.
    const ids=plan.ids.filter(untouched)
    if (ids.length!==plan.ids.length) return
    const proposed=new Set(plan.picks.flatMap(p=>p.ids))
    if(ids.length!==proposed.size||ids.some(id=>!proposed.has(id))||!applyCompared(plan))return
    setAttempt(last=>last?.report===plan?{...last,applied:true,credit:plan.ids}:last)
    if(lessonAnchor.current)lessonAnchor.current.open=false
    setShowCompleted(false)
    const unresolved=[...remaining].find(id=>!ids.includes(id))
    if(unresolved)reviewAt(unresolved)
  }

  function undoLesson(){
    dispatch({type: 'undoLesson'})
    setError('')
  }

  /** @param {string[]} ids @param {string|null} option */
  function choose(ids, option, single = false) {
    if(ids.length>1&&fragments.active&&ids.some(id=>fragments.reserved.has(id)||individual.has(id))) {
      setError('已有片段选择或单独调整。请按编号单独改选，或仅应用于未选的编号。')
      return
    }
    setSingleActions((last) => {
      const next = new Map(last)
      for (const id of ids) {
        if (single && ids.length === 1 && option) next.set(id, option)
        else next.delete(id)
      }
      return next
    })
    dispatch({type: 'choose', ids, option})
    setError('')
  }
  function exclude(id) {
    dispatch({type: 'exclude', id})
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
    if(busy||fragments.invalid||value===position)return
    const applying=positions.find(p=>p.id===value)
    dispatch({type: 'position', value, ids: applying ? matching(applying) : []})
    setError('')
    if(!positionPanel||!value)return
    const next=resolvePosition(applying,true)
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
  const shared=<SharedDecisions items={trial.report?.shared} labels={result.site_labels} {...{families,untouched,choices,available,unchanged,transfer}} demonstrations={new Map(demonstrations)} onPick={applyCompared}/>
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
        if(key==='extra'&&extraAnchor.current)extraAnchor.current.open=false
        setTool('')
        backToPreview()
      }}>返回片段确认</button>
  }
  // Keep warnings, existing examples and applied choices visible. Closed, duplicate
  // tool panels can be opened from the fragment menu while it is available.
  const useToolMenu=focused&&compact&&!fragments.error&&!fragments.invalid&&!unmatched.length&&
    !invalid.length&&!network?.blocked&&!network?.strategy&&!trial.instruction&&!lessonIds.length&&
    !sharedCount&&!positionCount&&!affected.length&&!error
  const showFamilies=complete?showCompleted:!useToolMenu||singleFamily||tool==='family'
  const tools = focused && (
    <>
      {positionCount > 0 && (
        <button type="button" className="preview-position" onClick={() => visitTool('position')}>
          {affected.length
            ? '查看位置批选 · 已选 ' + affected.length + ' 条'
            : '按位置统一选择 · 预览 ' + positionCount + ' 条'}
        </button>
      )}
      {(families.length > 0 || canLearn || canBatch) && (
        <MoreActions label="更多拆分工具">
          {useToolMenu && network && (
            <button type="button" onClick={() => reveal(networkSection)}>
              检查通式连接
            </button>
          )}
          {canLearn && (
            <button type="button" onClick={() => visitTool('lesson')}>
              用示范或要求批量拆分
            </button>
          )}
          {canBatch && (
            <button type="button" onClick={() => visitTool('batch')}>
              比较整批切法
            </button>
          )}
          {!!families.length && (
            <button type="button" onClick={() => visitTool('family')}>
              逐类比较整套取值
            </button>
          )}
          {compact && batchActions && (
            <button type="button" onClick={() => visitTool('extra')}>
              {batchActions}
            </button>
          )}
        </MoreActions>
      )}
    </>
  )
  const positionChoices=positions.length>0&&<div ref={positionAnchor} tabIndex={-1} className={positionPanel?'drawing-position-panel':'drawing-family'}>
        {returnLink('position')}
        <PositionChoices {...{positions,position,individual,available,demonstrations}} matching={plan=>plan.id===position?affected:matching(plan)}
          prominent={positionPanel} onChange={selectPosition}/>
        {!positionPanel&&affected.length>0&&<strong>按此位置选择 {affected.length} 条</strong>}
        {individual!==taught&&(individual.size>0||taught.size>0)&&<button className="text-button" type="button"
          onClick={()=>{dispatch({type: 'resetIndividual', taught});setError('')}}>
          {individual===initial?'撤销本轮预选，保留上次的拆分示例':'撤销本次逐类和逐条调整'}
        </button>}
      </div>
  const batch=<>
      {!positionPanel&&positionChoices}
      {!!menu.length&&<DrawingComparison key={JSON.stringify(base)} records={byId} {...{path,trial,base,menu,busy,setBusy}}
        onPick={applyCompared}/>}
  </>
  const review = unchanged && (
    <DrawingReview
      compact={compact}
      context={context}
      report={trial.report}
      advice={busy && advice?.pending ? null : advice}
      single={single}
      anchor={adviceAnchor}
      onPick={applyCompared}
      onScope={check}
    />
  )
  const { enabled: provided, initialRoute } = React.useContext(GuideContext)
  const hasGuide = actor && provided && !network?.blocked
  const [route, setRoute] = useState(() => {
    if (!hasGuide || resume || initialRoute === 'full') return 'full'
    // A successful probe can remove the last issue. Only restore a populated page.
    if (initialRoute === 'reasons' && unmatched.length) return 'reasons'
    return initialRoute || unmatched.length || remaining.size ? 'home' : 'full'
  })
  /** @param {string} core @param {boolean} [probe] @param {Record<string, string[]> | null} [choices] */
  const retryFromRoute = (core, probe = false, choices = null) => retryCore(core, probe, choices, route)
  const full = route === 'full'
  // Mount the tools on first use. Keep local instructions and comparison state
  // when navigating back, still keyed to the original trial and selection.
  const [toolsMounted, setToolsMounted] = useState(full)
  const toolsRoot = useRef(/** @type {HTMLDivElement|null} */ (null))
  /** @param {string} next */
  function go(next) {
    if (next === 'full') setToolsMounted(true)
    setRoute(next)
  }
  function openLinked() {
    go('full')
    setSingleId('')
    setTool('')
    setResumeAt(null)
    fragments.setOpen(true)
    requestAnimationFrame(() => {
      const heading = toolsRoot.current?.querySelector('.fc-heading button')
      if (heading) focusSection({ current: heading }, 'start')
      else backToPreview()
    })
  }
  const canCheck =
    !fragments.invalid && !!(count || undo.size || (expectedHead && (excludedIds.length || released.length)))
  const pendingList = unmatched.length > 0 && (
    <PendingList
      simple={!full}
      reasonFocus={full ? reasonFocus : null}
      anchor={unmatchedSection}
      formula={result}
      evidence={evidence.attached}
      onBack={full ? backToPreview : () => go('home')}
      onEdit={onEdit}
      onNetwork={
        network
          ? () => {
              go('full')
              requestAnimationFrame(() => reveal(networkSection))
            }
          : null
      }
      onProbe={allowProbe ? (core) => retryFromRoute(core, true) : null}
      records={byId}
      summary={reportSummary || null}
      items={unmatched}
      retained={retainedOnly}
      blocked={network?.blocked}
    />
  )
  const agentPanel = usePreviewAgent({
    path,
    trial,
    expectedHead,
    context: { ...context, book: fragments.book, rings: result.rings },
    unchanged: pristineAdvice,
    untouched: canSuggest,
    retryCore: retryFromRoute,
    enabled:
      !!actor &&
      !resume &&
      !network?.blocked &&
      !result.positions &&
      !lock &&
      !trial.instruction &&
      !trial.report?.selections?.length &&
      !trial.advice &&
      !!(families.length || unmatched.length) &&
      !fragments.invalid &&
      !previous,
    busy: !!busy || !!preview,
    show: full || route === 'home' || route === 'reasons',
    canRepair: probeEnabled && safeProbe && !expectedHead,
    onApply: (plan) => {
      if (plan.picks.every((p) => p.ids.every(canSuggest)) && applyCompared(plan)) {
        setShowCompleted(false)
        if (!full) go('home')
      }
    },
  })
  const guide = !full && (
    <MapCache.Provider value={mapCache}>
      <MatchGuide
        {...{ route, go, rows, familyProps, result, pendingList, expectedHead, count, canCheck, onEdit }}
        suggestions={agentPanel}
        onLinked={openLinked}
        canBatchFragments={!!fragmentBook?.fragments.length}
        retained={reportSummary?.retained}
        onCheck={() => check()}
        onStash={scratch ? () => saveProgress(progress.current) : null}
        warnings={
          <>
            {error && (
              <div role="alert" className="alert error">
                {error}
                {conflict && <div>{conflict}</div>}
              </div>
            )}
            {fragments.invalid && <p role="alert">片段选择需要核对，请打开全部工具处理。</p>}
            {!!result.pins?.length && <p>保存时将锁定 {result.pins.length} 处骨架。</p>}
            {manual > 0 && (
              <label className="check-inline">
                <input
                  type="checkbox"
                  checked={lock}
                  onChange={(e) => {
                    dispatch({ type: 'lock', checked: e.target.checked })
                    setError('')
                  }}
                />
                锁定本次选择的 {manual} 条分配结果
              </label>
            )}
          </>
        }
      />
    </MapCache.Provider>
  )
  const toolsView = toolsMounted && (
    <div ref={toolsRoot} hidden={!full} style={{ display: full ? 'contents' : 'none' }}>
    <section className={'drawing-results'+(compact?' drawing-many':'')+(focused?' preview-tasks':'')+(useToolMenu?' preview-tool-menu':'')} aria-label="匹配结果">
        {hasGuide && (
          <button type="button" className="text-button match-overview-link" onClick={() => go('home')}>
            查看总览
          </button>
        )}
      {!!result.pins?.length&&<p role="status">确认保存时，将为本次采用的分子锁定 {result.pins.length} 处骨架。</p>}
      <div ref={overview} tabIndex={-1} className={'drawing-sample drawing-overview'+(expanded?' expanded':'')}>
          <div className="drawing-core" hidden={compactOverview && !formulaOpen}>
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
              [...pendingCounts].map(([code,n])=><button key={code} type="button" className="text-button preview-risk"
                onClick={()=>openPending(code)}>{reasons[code]} {n} 条</button>)}
            {invalid.length>0&&<button type="button" className="text-button preview-risk" onClick={()=>reveal(invalidSection)}>导入异常 {invalid.length} 条</button>}
            {count>0&&!(unchanged&&trial.report?.drawing_summary)&&<strong>本图已选 {count} / {records.length} 条{complete&&!ready&&'，待核验'}</strong>}
            {batchCount>0&&<span>批选 {batchCount} 条{reused>0&&' · 沿用 '+reused+' 条'}{adjusted>0&&' · 单独调整 '+adjusted+' 条'}</span>}
            {!retainedOnly&&count>manual&&(!focused||!auto.length)&&<span>自动匹配 {count-manual} 条</span>}
            {auto.length>0&&<button type="button" className="text-button" aria-expanded={lookup}
              onClick={()=>setLookup(!lookup)}>{lookup?'收起编号查询':focused&&!retainedOnly&&count>manual?'自动匹配 '+(count-manual)+' 条':'按编号查看'}</button>}
            {!!protectedIds.length&&<span>受保护 {protectedIds.length} 条</span>}
            {!!heldBack.length&&<span>暂不采用 {heldBack.length} 条</span>}
            <span className="lesson-guide" ref={guideAnchor}/>
          </div>
            {compactOverview && (
              <button
                type="button"
                className="text-button"
                aria-expanded={formulaOpen}
                onClick={() => setFormulaOpen(!formulaOpen)}
              >
                {formulaOpen ? '收起通式' : '查看通式'}
              </button>
            )}
          <Destinations {...{rows,origins,counts}} reselected={new Set(result.previous_batch_ids?.filter(id=>
            originCodes.get(id)==='manual'&&taught.get(id)===choices.get(id)))}/>
            <EquivalentPathNotice ids={result.equivalent_path_ids} remaining={remaining} />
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
        {!!learned.size && (
          <div className="form-strip learned-banner" role="status">
            <strong>按规则已填 {selection.learned_ids?.length || 0} 条</strong>
            <button type="button" className="text-button" onClick={undoLesson}>
              撤销批填，保留手选
            </button>
          </div>
        )}
      {unchanged&&!lock&&!repeatedGroups&&<BatchReview review={reviewGroups}/>}
      {lookup&&auto.length>0&&<AutomaticMatches rings={result.rings} variants={result.stereo_rings} previous={owners} labels={result.site_labels} assignments={result.auto} records={byId} ids={auto}
        excluded={excluded} undo={undo} onExclude={exclude}/>}
      {positionPanel&&expectedHead&&positionChoices}
      <MapCache.Provider value={mapCache}>
          {full && pendingList}
        <FragmentChoices tools={tools} issues={evidence.other} onProblems={unmatched.length?()=>openPending():null} focused={focused} remaining={remaining} records={byId} choices={choices} site={site} onSite={filterSite} focusGroup={focusGroup} model={fragments} busy={!!busy} canReview={id=>families.some(f=>f.ids.includes(id))} changed={()=>{
          setSingleId('');setError('');closePreview();setShowCompleted(false)
        }} held={fragmentHolds({undo,excluded,individual,originCodes,choices,reserved:fragments.reserved})}
          onReview={reviewAt} onSingle={id=>reviewAt(id,true)}/>
      </MapCache.Provider>
      {network&&<NetworkCheck anchor={networkSection} onEdit={onEdit} onBack={backToPreview} check={network} active={networkFocus}
        focus={value=>{setNetworkFocus(value);if(value!=null)setFormulaOpen(true)}}
        enabled={unchanged&&trial.report?.network_ai} failed={!auto.length&&!families.length}
        path={path} jobId={jobId} expectedHead={expectedHead} retry={unchanged&&retryNetwork}/>}
      {!lock&&(canLearn||canBatch||sharedCount>0)&&candidates.length>0&&<section className="drawing-review" aria-label="选择本轮示范">
        <p>单独调整两条后可自动试算。勾选只用于本轮自定义分析。</p>
        <div className="drawing-checks">{candidates.map(([id])=><label key={id}>
          <input type="checkbox" ref={singleId===id?singleCheck:null} checked={!!examples.get(id)?.demonstrate}
            onChange={e=>dispatch({type:'demonstrate',id,checked:e.target.checked})}/>
          将 {id} 作为示范
        </label>)}</div>
      </section>}
      {progressReport&&<details className="drawing-review">
        <summary>最近一次批量分析 · 当前保留 {progressReport.retained} 条</summary>
        <p>分析前可核对 {attempt.targets} 条，示范 {attempt.examples} 条。等待 {(attempt.ms/1000).toFixed(1)} 秒。
          模型尝试 {progressReport.turns} 轮，收到 {progressReport.replies} 轮回复，其中 {attempt.report.analysis?.trials||0} 轮完成整批试算。</p>
        <p>仅供查看 {progressReport.review} 条，可填 {progressReport.ready} 条，已点击填入 {progressReport.accepted} 条。
          其中 {progressReport.accepted-progressReport.retained} 条已不再保留。当前保留按编号和选项核对，手选和撤销不计入。条数不代表节省的操作次数。</p>
      </details>}
      {canLearn&&<DrawingLesson onReport={(report,ms)=>setAttempt({job:jobId,targets:lessonTargets.size,examples:lessonIds.length,report,ms})}
        onInspect={id=>reviewAt(id,true,true)} path={path} base={base} context={context} examples={lessonIds}
        guide={!busy&&lessonTargets.size>1&&{active:lessonTargets,anchor:guideAnchor,onReview:id=>reviewAt(id,true,true)}}
        back={returnLink('lesson')} canAsk={trial.report?.lesson_ai} busy={busy} initial={trial.instruction} onApply={fillLesson} anchor={lessonAnchor}/>}
      {result.positions&&<AttachmentResults {...{result,choices,available}}/>}
      {positionPanel&&!expectedHead&&positionChoices}
      {!!plans.size&&<BatchCutPlans back={returnLink('batch')} {...{plans,path,expectedHead,jobId,busy,untouched,remaining,batches,redo,available,choices}}
        data={result.batch_cuts} active={selection.batches||[]} examples={demonstrations} anchor={batchAnchor}
        onChange={action=>{
          if(action.type==='batch'){
            const applied=new Set(action.batch.ids)
            const unresolved=[...remaining].find(id=>!applied.has(id))
            if(unresolved)reviewAt(unresolved)
          }
          setShowCompleted(false);dispatch(action);setError('')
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
              <button
                className="button secondary small"
                type="button"
                onClick={() => retryFromRoute(item.core, true, item.atom_choices)}
              >
                试用 {item.label} 方案
              </button>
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
                <button
                  className="button secondary small"
                  type="button"
                  onClick={() => retryFromRoute(missing.core, true, missing.atom_choices)}
                >
                  补入 {missing.label} 重新预览
                </button>
          </div>
        </div>
      </section>}
      {unchanged&&[...suggestions].map(([core,ids])=><div className="drawing-review" key={core}>
        <div className="drawing-sample">
          <Mol smiles={core} monochrome alt="待确认立体构型"/>
          <div>
            <strong>有 {ids.length} 条输入标明了此构型</strong>
            <p>{ids.slice(0,6).join('、')}{ids.length>6?' 等':''}。当前通式未明确该构型，其他构型需另行核对。</p>
                  <button
                    className="button secondary small"
                    type="button"
                    onClick={() => retryFromRoute(core)}
                  >
                    按此构型重新预览
                  </button>
          </div>
        </div>
      </div>)}
      {protectedIds.length>0&&<details className="drawing-list">
        <summary>受保护，保留原拆分结果（{protectedIds.length}）</summary>
        {protectedIds.join('、')}
        <p>已锁定的编号如需修改，请先在分子追溯中解锁。</p>
      </details>}
      {invalid.length>0&&<details className="drawing-list" ref={invalidSection}>
        <summary>导入异常（{invalid.length}）</summary>
        <p>当前项目不能替换清单。请先保留已有决定，在原表修正后，关闭预览，选择“切换项目”中的“新建项目”重新导入。原项目和已保存稿件会保留。</p>
        {invalid.map(({id,line,problems,raw},i)=><p key={i}>第 {line} 行{id&&' · '+id} · {problems.map(k=>issueName[k]||k).join('、')}
          {raw&&<> · 原值 <code>{raw}</code></>}</p>)}
        <button type="button" className="text-button" onClick={backToPreview}>返回匹配预览</button>
      </details>}
      {undoable.length>0&&<details className="drawing-list">
        <summary>撤回上次的拆分示例并恢复原拆分结果{undo.size>0&&'（已选 '+undo.size+' 条）'}</summary>
        <div className="drawing-checks">{undoable.map(id=><label key={id}>
          <input type="checkbox" checked={undo.has(id)} onChange={()=>{dispatch({type: 'withdraw', id});setError('')}}/>
          撤回 {id}
        </label>)}</div>
      </details>}
      {!!heldBack.length&&<div className="drawing-family">
        <p>已明确暂不采用 {heldBack.length} 条，统一选择会跳过这些编号。暂缓仅本轮有效，暂存后继续仍属本轮。保存时可能沿用旧稿的拆分，重开后可重新选择。需长期保护的编号请单独选定并锁定。</p>
        <button type="button" className="text-button" onClick={()=>{
          dispatch({type: 'releaseHeld', ids: heldBack, taught})
          setError('')
        }}>取消暂不采用，恢复已有拆分示例和统一选择</button>
      </div>}
      {compact&&batchActions?<details ref={extraAnchor} className="drawing-batch-tools"
        open={trial.report?.shared?.some(q=>q.kind==='swap'&&q.ids.some(untouched))||undefined}>
        <summary>{!positionPanel&&'批量处理　'}{batchActions}</summary>
        {returnLink('extra')}
        {shared}
        {batch}
      </details>:batch}
      {complete&&<button className="button secondary small" type="button" aria-expanded={showCompleted}
        onClick={()=>setShowCompleted(!showCompleted)}>{showCompleted?'收起已处理类别':'查看或调整例外'}</button>}
      {showFamilies&&!!families.length&&!singleFamily&&focused&&
        <div className="preview-family-heading" ref={familyAnchor} tabIndex={-1}>
          <strong>逐类比较整套取值</strong>　核对同一分子的不同拆分方式和差异位点。{returnLink('family')}
        </div>}
      {showFamilies&&(singleFamily?<section className="preview-single" aria-label="单独调整分子">
        <div><strong>只调整 {singleId}</strong>　其他编号保持原选择。
          {tool==='guide'&&canLearn?
            <button type="button" className="text-button" onClick={()=>{setSingleId('');visitTool('lesson')}}>返回示范核对</button>:
            <button type="button" className="text-button" onClick={()=>{setSingleId('');backToPreview()}}>返回片段确认</button>}
        </div>
        <DrawingFamily {...familyProps} compact initiallyOpen singleOnly key={singleId}
          initialSample={singleId} family={singleFamily} onChoose={chooseSingle}/>
      </section>:compact?<FamilyReview families={families} {...familyProps}/>:
        families.map((family,index)=><DrawingFamily key={family.key} {...familyProps} {...{family,index}} initiallyOpen={index===0}/>))}
    </section>
    <div className="drawing-footer">
      {error&&<div role="alert" className="alert error">{error}{conflict&&<div>{conflict}</div>}</div>}
      <div>
          {count > 0 && unmatched.length > 0 && reportSummary && !undo.size && (
            <span className="match-save">
              本图拟采用 {count} / {records.length} 条{expectedHead ? ' · 核对原稿沿用情况' : ' · 仅为部分稿'}
            </span>
          )}
        {count+undo.size>0&&(!unchanged||!trial.report?.drawing_summary||undo.size>0)&&<strong>拟采用 {count} 条{undo.size>0&&' · 撤回 '+undo.size+' 条'}</strong>}
        {count>0&&remaining.size>0&&<span className="drawing-pending">{remaining.size} 条待选，未计入本次采用{focused&&firstDraft?' · 现在保存将只建立部分稿':''}</span>}
        {!!suggestedCount&&<button type="button" className="text-button" onClick={()=>focusSection(adviceAnchor)}>
          查看建议 · {suggestedCount} 条
        </button>}
        {!busy&&!count&&!undo.size&&!suggestedCount&&<span>{remaining.size ? '请先选择拆分方式' : '尚未选用本图取值'}</span>}
        {canLearn&&!!lessonIds.length&&!transfer&&!hasBatchExamples?<button type="button" className="text-button" onClick={()=>visitTool('lesson')}>用 {lessonIds.length} 条示范批量拆分</button>:hasBatchExamples&&<button type="button" className="text-button" onClick={()=>visitTool('batch')}>查看符合示例的整批切法</button>}
        {transfer&&<button type="button" className="text-button" onClick={()=>focusSection(teachingAnchor)}>可按示例批量应用 {transfer.ids.length} 条 · 查看</button>}
        {manual>0&&<label className="check-inline" title="保存时保护这些编号的取代基归属。骨架锁定在通式编辑中单独设置。">
          <input type="checkbox" checked={lock} onChange={e=>{dispatch({type: 'lock', checked: e.target.checked});setError('')}}/>
          锁定本次选择的 {manual} 条分配结果
        </label>}
      </div>
      <div className="chips">
        {scratch&&<button type="button" className="button secondary" onClick={()=>saveProgress(progress.current)}
          title="只暂存到当前账号和基础稿，不提交版本，不锁定分配结果或保存模型授权">暂存并退出</button>}

        <button type="button" className={'button '+((ready||focused&&remaining.size)&&!error?'secondary':'primary')}
          title={focused&&remaining.size?'检查部分稿，未选行不会按本通式采用':undefined}
          disabled={!canCheck}
            onClick={() => check()}
          >
            {inspectLabel}
          </button>
        {ready&&!preview&&!error&&<button type="button" className="button primary" onClick={()=>save(true)}>
          {firstDraft?draftLabel:actor?'确认保存新版本':'确认保存拆分结果'}</button>}
      </div>
    </div>
    </div>
  )
  return (
    <PreviewText.Provider value={result.display_text || {}}>
      {!!actor && !resume && !network?.blocked && !result.positions && (
        <MapCache.Provider value={mapCache}>
          {route !== 'home' && agentPanel}
          {canLearn && !trial.instruction && !lessonIds.length && (
            <PreferenceCoach
              {...{ root, actor, path, base, context, trial }}
              busy={busy || preview}
              allowAI={trial.report?.preview_ai === true}
              manual={candidates.filter(([id, option]) => singleActions.get(id) === option)}
              targets={lessonTargets}
              onApply={(plan) => {
                if (plan.ids.every(canSuggest) && applyCompared(plan) && !full) go('home')
              }}
            />
          )}
          {!full && !!learned.size && (
            <div className="agent-progress">
              <strong>本轮批量填入 {selection.learned_ids?.length || 0} 条</strong>
              <button
                type="button"
                className="text-button"
                disabled={!!busy || !!preview}
                onClick={undoLesson}
              >
                撤销批填，保留手选
              </button>
            </div>
          )}
        </MapCache.Provider>
      )}
      {guide}
      {toolsView}
    {preview&&<DecisionDialog title="批量提取取代基" className="drawing-confirm" busy={!!busy} pending={busy} onBack={()=>closePreview()}>
      <div className="core-options"><section>
        {actor&&<strong className="drawing-intent">{partial||firstDraft&&count<records.length
          ?'将建立待核对稿，未采用的编号仍保留在清单中。'
          :firstDraft?'将创建基础稿':'将另存新版本，保留原稿'}
          {!(firstDraft&&count<records.length)&&(openDocument?'，保存后查看正文。':'，保存后核对取代基。')}</strong>}
        {!!chosenPlan.pinned_count&&<strong>同时固定选中骨架 {chosenPlan.pinned_count} 处，后续改稿将核对其原子与连接。</strong>}
        {preview.strict.scope_label&&<strong>整批将改为{preview.strict.scope_label}</strong>}
        {!!preview.strict.released_ids?.length&&<p>取消排除 {preview.strict.released_ids.join('、')}</p>}
        {!!affected.length&&<p>按位置批选 {affected.length} 条 · {affected.join('、')}</p>}
        {!!heldBack.length&&<p>暂缓仅本轮有效 · {heldBack.join('、')}。本次不提交这些选择，不新增锁定。</p>}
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
    </PreviewText.Provider>
  )
}

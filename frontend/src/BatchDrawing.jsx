import React, { useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Pencil, ZoomIn, ZoomOut } from 'lucide-react'
import { api } from './api'
import { prepareAI, previewRequest } from './aiPreview'
import { Badge, Field, Modal, Mol } from './common'
import { DecisionDialog, planBlocked, SaveImpact, usePreviewTicket } from './Stage1Save'
import Fragment from './AssignmentFragment'
import DrawingReview, { ComparedFragments, DrawingSummary, PositionChoices, SharedDecisions, TeachingAdvice, suggestedCut, useTeaching } from './DrawingReview'
import ComparisonControls, {useCutComparison} from './CutComparison'
import './BatchDrawing.css'
import './CanvasSelection.css'

function atomChoices(text) {
  if (!text.trim()) return null
  const choices = {}
  for (const pair of text.replace(/\s/g,'').toUpperCase().split(/[;；]/)) {
    const match = /^(X[1-9]\d*)=(.+)$/.exec(pair)
    if (!match || match[2].includes('=') || Object.hasOwn(choices,match[1])) {
      throw new Error('每个 X 位只能定义一次。多位用分号分隔，如 X1=CH/N；X2=O/S。')
    }
    const values = match[2].split('/')
    if (values.some(v=>!['CH','C','N','O','S'].includes(v)) || new Set(values).size!==values.length) {
      throw new Error(match[1]+' 的选项只能使用 CH、C、N、O、S，每种只写一次。')
    }
    choices[match[1]] = values
  }
  return choices
}

const atomText = choices => Object.entries(choices).map(([k,v])=>k+'='+v.join('/')).join('；')

function groupAtoms(group) {
  if (!group) return ''
  const count = group.x_sites || Object.keys(group.atom_choices || {}).length || Number(!!group.x1)
  return Array.from({length:count},(_,i)=>{
    const name = 'X'+(i+1)
    return name+'='+(group.atom_choices?.[name] || ['CH','N']).join('/')
  }).join('；')
}

function RepresentativeInput({records, onDraw, replacing}) {
  const [expanded, setExpanded] = useState(false)
  const [selected, setSelected] = useState(null)
  const choices = useMemo(()=>records.filter(row=>row.key&&!row.problems?.length),[records])
  const sample = choices.find(row=>row.id===selected) || choices[0]
  if (!sample) return null
  return <details onToggle={event=>setExpanded(event.currentTarget.open)}>
    <summary>从已有分子中选取母核</summary>
    {expanded&&<div className="drawing-sample">
      <Mol compact monochrome smiles={sample.key} alt={'代表分子 '+sample.id}/>
      <div>
        <div className="drawing-filters">
          <Field label="选择代表分子"><select value={sample.id} onChange={e=>setSelected(e.target.value)}>
            {choices.map(row=><option key={row.id} value={row.id}>{row.id}</option>)}
          </select></Field>
          <button type="button" className="button secondary" onClick={()=>onDraw(sample)}>
            <Pencil size={15}/>从该分子选母核
          </button>
        </div>
        <p>在画布上框选希望保留的结构，或点选一条键切分。
          {replacing&&'点击「按此通式预览拆分」后才会替换当前通式和 X 位取值。'}</p>
      </div>
    </div>}
  </details>
}

function toggle(set, key) {
  const next = new Set(set)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  return next
}

function Exceptions({ids, excluded, undo, onExclude}) {
  const count = ids.filter(id=>excluded.has(id)&&!undo.has(id)).length
  return <details className="drawing-exceptions">
    <summary>逐行排除例外{count>0&&'（已排除 '+count+' 条）'}</summary>
    <div className="drawing-checks">{ids.map(id=><label key={id}>
      <input type="checkbox" checked={excluded.has(id)&&!undo.has(id)} disabled={undo.has(id)}
        onChange={()=>onExclude(id)}/>排除 {id}
    </label>)}</div>
  </details>
}

function AutomaticMatches({labels, assignments, records, ids, excluded, undo, onExclude}) {
  const [sample,setSample] = useState(ids[0])
  return <details className="drawing-list">
    <summary>自动匹配的编号（{ids.length}）</summary>
    <div className="drawing-sample">
      <Mol compact monochrome smiles={records.get(sample)?.key} alt={'分子 '+sample}/>
      <div>
        <Field label="查看自动匹配结果"><select value={sample} onChange={e=>setSample(e.target.value)}>
          {ids.map(id=><option key={id}>{id}</option>)}
        </select></Field>
        <div className="drawing-terms">
          {assignments?.[sample]?.map((term,i)=><Fragment labels={labels} key={i} term={term}/>)}
        </div>
      </div>
    </div>
    <Exceptions {...{ids,excluded,undo,onExclude}}/>
  </details>
}

function DrawingFamily({labels, family, index, initiallyOpen, records, choices, excluded, undo, onChoose, onExclude, untouched, remaining}) {
  const [open,setOpen] = useState(initiallyOpen)
  const [sample,setSample] = useState(family.ids[0])
  const [highlight,setHighlight] = useState(0)
  const alignments = family.alignments?.[sample]
  const available = family.ids.filter(id=>!excluded.has(id)&&!undo.has(id))
  const editable = available.includes(sample)
  const chosen = available.filter(id=>choices.has(id))
  // A released exception still needs a decision, even though it is no longer untouched.
  const waiting = available.filter(id=>remaining.has(id))
  const pending = available.filter(untouched)
  const excludedCount = family.ids.filter(id=>excluded.has(id)&&!undo.has(id)).length
  const undoCount = family.ids.filter(id=>undo.has(id)).length
  function viewSample(id) {
    setSample(id)
    setHighlight(0)
  }
  return <details className="drawing-family" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>第 {index+1} 类 · {family.ids.length} 条 · {family.options.length} 种拆分方式
      {!!chosen.length&&<Badge tone="good">已选 {chosen.length} 条</Badge>}
      {!!waiting.length&&<Badge tone="warn">待选择 {waiting.length} 条</Badge>}
      {!!excludedCount&&<Badge>已排除 {excludedCount} 条</Badge>}
      {!!undoCount&&<Badge>撤回 {undoCount} 条</Badge>}
      {available.length>chosen.length+waiting.length&&<Badge>暂不采用 {available.length-chosen.length-waiting.length} 条</Badge>}
    </summary>
    {open&&<div className="drawing-family-body">
      <div className="drawing-sample">
        <Mol compact monochrome smiles={records.get(sample)?.key} atoms={alignments?.[highlight]} alt={'分子 '+sample}/>
        <div>
          <p>{family.reason}</p>
          {alignments?.length>1 && <div>
            <div className="form-strip">{alignments.map((_,i)=><button type="button" className="text-button" key={i}
              aria-pressed={highlight===i} onClick={()=>setHighlight(i)}>骨架位置示例 {i+1}</button>)}</div>
            <p>高亮部分为可能的骨架位置。采用取值后仍需核对原子位置。</p>
          </div>}
          <Field label="查看本类分子"><select value={sample} onChange={e=>viewSample(e.target.value)}>
            {family.ids.map(id=><option key={id} value={id}>{id}{undo.has(id)?'（撤回）':excluded.has(id)?'（已排除）':''}</option>)}
          </select></Field>
          {family.ids.length>1&&<Field label={'单独调整 '+sample}>
            <select disabled={!editable} value={editable?choices.get(sample)||'':''}
              onChange={e=>onChoose([sample],e.target.value)}>
              <option value="">{editable?(remaining.has(sample)?'待选择':'暂不采用'):undo.has(sample)?'已撤回':'已排除'}</option>
              {family.options.map((option,n)=><option key={option.key} value={option.key}>拆分方式 {n+1}</option>)}
            </select>
          </Field>}
        </div>
      </div>
      <Exceptions {...{excluded,undo}} ids={family.ids} onExclude={id=>{
        if (!available.length) viewSample(id)
        onExclude(id)
      }}/>
      {!editable&&available.length>0&&<p role="status">
        {sample} 已{undo.has(sample)?'撤回':'排除'}，请切换分子后再调整拆分方式。
        <button type="button" className="text-button" onClick={()=>viewSample(available[0])}>切换到 {available[0]}</button>
      </p>}
      {editable&&<div className="drawing-options">
        {family.options.map((option,n)=>{
          const selected = chosen.filter(id=>choices.get(id)===option.key)
          const previous = option.suggested_ids || []
          const references = (option.reference_ids?.[sample] || []).filter(id=>!excluded.has(id)&&!undo.has(id))
          const applied = selected.length===available.length
          const changing = available.filter(id=>!untouched(id)&&choices.get(id)!==option.key)
          return <div key={option.key} className={'drawing-option'+(selected.length?' selected':'')}>
            <div className="form-strip">
              <strong>拆分方式 {n+1}{option.scope_label&&" · "+option.scope_label}</strong>
              {!!selected.length && <Badge tone="good">已选 {selected.length} 条</Badge>}
              {!!previous.length && <span>上次的拆分示例 {previous.length} 条</span>}
              {!!references.length && <details>
                <summary>同批参照 {references.length} 条，仍需确认</summary>
                {references.join('、')}
              </details>}
              {pending.length>0&&pending.length<available.length&&
                <button type="button" className="button secondary small" onClick={()=>onChoose(pending,option.key)}>
                  拆分方式 {n+1} · 仅应用于未选的 {pending.length} 条
                </button>}
              {changing.length>0&&family.ids.length>1
                ? <details key={JSON.stringify([sample,changing,pending])}>
                    <summary>整类改用拆分方式 {n+1} · 替换 {changing.length} 条</summary>
                    <p>将替换已选或暂不采用的编号 {changing.join('、')}。</p>
                    <button type="button" className="button secondary small" onClick={()=>onChoose(available,option.key)}>
                      确认改用拆分方式 {n+1}（{available.length} 条）
                    </button>
                  </details>
                : (pending.length===available.length||!pending.length)&&
                  <button type="button" className="button secondary small"
                    aria-pressed={applied} onClick={()=>onChoose(available,option.key)}>
                    采用拆分方式 {n+1}（{available.length} 条）
                  </button>}
            </div>
            <div className="drawing-terms">
              {option.assignments[sample].map((term,i)=><Fragment labels={labels} key={i} term={term}/>)}
            </div>
            {selected.length>0 && <details><summary>本次采用的编号</summary>{selected.join('、')}</details>}
          </div>
        })}
      </div>}
      {editable&&!!chosen.length && <button type="button" className="text-button" onClick={()=>onChoose(chosen,null)}>取消本类选择</button>}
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
    <ComparisonControls title="比较整批拆分方式" available={trial.available} busy={!!busy}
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
  return left.position===right.position && same(left.excluded_ids,right.excluded_ids) &&
    same(left.undo_ids,right.undo_ids) && current.size===right.individual.length &&
    right.individual.every(([id,option])=>current.get(id)===option)
}

function focusSection(ref) {
  ref.current?.focus({preventScroll:true})
  ref.current?.scrollIntoView({block:'center'})
}

function DrawingResults({trial, records, path, expectedHead, onSaved, busy, setBusy, error, setError, retryCore, scratch, saveProgress, progress}) {
  const {jobId, result} = trial
  const {auto_ids:auto, protected_ids:protectedIds, pending, families, undoable_ids:undoable=[]} = result
  const positions = result.position_choices || []
  const resume = trial.restored
  const [position,setPosition] = useState(resume?.position||'')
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
    undoable.filter(id=>taught.has(id)).map(id=>[id,taught.get(id)])))
  const [filter,setFilter] = useState('')
  const [expanded,setExpanded] = useState(false)
  const [excluded,setExcluded] = useState(()=>new Set(resume?.excluded_ids||result.excluded_ids))
  const [undo,setUndo] = useState(()=>new Set(resume?.undo_ids))
  const [lock,setLock] = useState(false)
  const [preview,setPreview] = useState(null)
  usePreviewTicket(preview?.preview_id)
  const [useLimited,setUseLimited] = useState(false)
  const chosenPlan = useLimited&&preview?.limited ? preview.limited : preview?.strict
  const [saveError,setSaveError] = useState('')
  const byId = useMemo(()=>new Map(records.map(row=>[row.id,row])),[records])
  const available = id => !excluded.has(id)&&!undo.has(id)
  const rule = positions.find(p=>p.id===position)
  const matching = p => Object.keys(p.options_by_id).filter(id=>available(id)&&!individual.has(id))
  const affected = rule ? matching(rule) : []
  const choices = new Map(affected.map(id=>[id,rule.options_by_id[id]]))
  for (const [id,option] of individual) {
    if (option) choices.set(id,option)
  }
  const excludedIds = [...excluded].filter(id=>!undo.has(id))
  const selections = []
  for (const family of families) {
    for (const option of family.options) {
      const ids = family.ids.filter(id=>available(id)&&choices.get(id)===option.key)
      if (ids.length) selections.push({family:family.key,option:option.key,ids})
    }
  }
  const heldBack = [...individual].filter(([id,value])=>!value&&available(id)).map(([id])=>id)
  const manual = selections.reduce((sum,item)=>sum+item.ids.length,0)
  const count = auto.filter(available).length + manual
  const undecided = id=>available(id)&&!choices.has(id)&&!individual.has(id)
  const remaining = new Set(families.flatMap(f=>f.ids.filter(undecided)))
  const [firstOpen] = useState(()=>families.length>8 ? families.findIndex(f=>f.ids.some(undecided)) : 0)
  const [pendingOnly,setPendingOnly] = useState(false)
  const released = result.excluded_ids.filter(id=>!excluded.has(id)&&!undo.has(id))
  const suggestions = new Map()
  for (const {id,suggested_core:core} of pending) {
    if (core) suggestions.set(core,[...(suggestions.get(core)||[]),id])
  }
  const historical = new Set([...undoable,...result.excluded_ids])
  const untouched = id=>available(id)&&!historical.has(id)&&!individual.has(id)&&!choices.has(id)
  const menu = []
  if (positions.length>=2 && Object.keys(positions[0].options_by_id).some(id=>
    untouched(id)&&positions.every(p=>Object.hasOwn(p.options_by_id,id)))) {
    menu.push({key:'',label:'跨类比较共同位置'})
  }
  families.forEach((f,i)=>{
    if (f.options.length>=2&&!f.alignments&&f.ids.some(untouched)
        &&f.options[0].assignments[f.ids[0]].some(term=>/^R\d+=/.test(term))) {
      menu.push({key:f.key,label:'第 '+(i+1)+' 类 · '+f.ids.filter(untouched).length+' 条未选'})
    }
  })
  const base = {expected_head:expectedHead,job_id:jobId,selections,excluded_ids:excludedIds,
    undo_ids:[...undo],held_ids:[...individual.keys()]}
  const unchanged = !resume&&individual===initial&&!position&&!undo.size&&!lock&&
    excluded.size===result.excluded_ids.length&&result.excluded_ids.every(k=>excluded.has(k))
  const demonstrated = manual>0 && selections.every(p=>p.ids.every(id=>examples.get(id)===p.option))
  const focus = demonstrated && !undo.size && !lock && !position && !trial.instruction && menu.find(m=>m.key)?.key
  const context = {labels:result.site_labels,families,records:byId}
  const adviceAnchor = useRef(null)
  const teachingAnchor = useRef(null)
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
  const ready = unchanged&&trial.report?.preview_id
  const draft = useMemo(()=>({
    expected_head:expectedHead,job_id:jobId,instruction:trial.instruction,
    individual:[...individual],position,excluded_ids:[...excluded],undo_ids:[...undo],
  }),[expectedHead,jobId,trial.instruction,individual,position,excluded,undo])
  // Opening a result, or restoring a saved draft, should not trigger a discard warning.
  const fromScratch = !!resume && (resume===scratch?.draft || !!resume.fromScratch)
  const baseline = fromScratch && scratch?.draft || {
    individual:[...initial],position:'',excluded_ids:result.excluded_ids,undo_ids:[],
  }
  const dirty = (lock && manual>0) || !sameChoices(draft,baseline)
  useLayoutEffect(()=>{
    progress.current = {draft,fromScratch,dirty,changed:!unchanged}
  },[progress,draft,fromScratch,dirty,unchanged])

  function applyCompared({picks,choice}) {
    // Keep a shared position switchable. Never extend the server's picks to an
    // extra row, such as a previous teaching or an individually cleared decision.
    const shared = positions.find(p=>p.id===choice)
    const proposed = new Map(picks.flatMap(p=>p.ids.map(id=>[id,p.option])))
    if (shared && matching(shared).length===proposed.size &&
        matching(shared).every(id=>proposed.get(id)===shared.options_by_id[id])) {
      setPosition(shared.id)
      setError('')
      return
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
  }

  function choose(ids,option) {
    const next = new Map(individual)
    const lessons = new Map(examples)
    for (const id of ids) {
      if (!available(id)) continue
      // Explicitly clearing a row also holds it back from future shared actions.
      next.set(id,option || '')
      if (option) lessons.set(id,option)
      else lessons.delete(id)
    }
    setExamples(lessons)
    setIndividual(next)
    setError('')
  }
  function exclude(id) {
    setExcluded(toggle(excluded,id))
    setError('')
  }

  async function check(scopeOption=null) {
    setBusy('正在检查本次改动…')
    setError('')
    setSaveError('')
    try {
      const plan = await api(path+'/preview',{method:'POST',body:{
        expected_head:expectedHead, job_id:jobId, selections, excluded_ids:excludedIds,
        undo_ids:[...undo], lock:lock&&manual>0, instruction:trial.instruction,scope_option:scopeOption,
      }})
      setUseLimited(false)
      setPreview(plan)
    } catch (error) {
      setError(error.message)
    } finally {
      setBusy('')
    }
  }

  async function save(direct=false) {
    if (busy || (direct ? !ready : !preview || planBlocked(chosenPlan))) return
    setBusy('正在保存整批分配结果…')
    setSaveError('')
    try {
      const response = await api(path+'/apply',{method:'POST',body:{
        expected_head:expectedHead, preview_id:direct?ready:preview.preview_id, confirmed:true,
        choice:!direct&&useLimited?'limited':'strict',
      }})
      await onSaved(response)
    } catch (error) {
      if (error.status===409 || direct) {
        setPreview(null)
        setError(error.message)
      } else setSaveError(error.message)
    } finally {
      setBusy('')
    }
  }

  return <>
    <section className="drawing-results" aria-label="批量拆分结果">
      {!!result.pins?.length&&<p role="status">确认保存时，将为本次采用的分子锁定 {result.pins.length} 处骨架。</p>}
      <div className={'drawing-sample drawing-overview'+(expanded?' expanded':'')}>
        <div className="drawing-core">
          <Mol smiles={result.core} xSites={result.x_sites} monochrome alt="预览通式"
            onEdit={()=>setExpanded(!expanded)} editLabel={expanded?'收起通式大图':'放大预览通式'}/>
          {expanded?<ZoomOut size={16} aria-hidden="true"/>:<ZoomIn size={16} aria-hidden="true"/>}
        </div>
        <div>
          <div className="drawing-totals" role="status">
            {remaining.size>0&&<strong>待选拆分方式 {remaining.size} 条</strong>}
            {pending.length>0&&<strong>暂未匹配 {pending.length} 条</strong>}
            {count>0&&!(unchanged&&trial.report?.drawing_summary)&&<strong>本图已选 {count} / {records.length} 条</strong>}
            {count>manual&&<span>自动匹配 {count-manual} 条</span>}
            {!!protectedIds.length&&<span>受保护 {protectedIds.length} 条</span>}
            {!!heldBack.length&&<span>暂不采用 {heldBack.length} 条</span>}
          </div>
          {unchanged&&trial.report?.drawing_summary&&<DrawingSummary summary={trial.report.drawing_summary}/>}
          {trial.instruction&&<p>本次偏好 · {trial.instruction}</p>}
          {!unchanged&&<p>选择已调整，请重新检查分子还原情况和覆盖范围。</p>}
          {!!released.length&&<p>已取消排除 {released.length} 条。没有选定拆分方式的编号仍待核对。</p>}
          {!!excludedIds.length && <p>已排除 {excludedIds.length} 条，保存后保留为例外。</p>}
        </div>
      </div>
      {resume&&<p role="status">{resume.local?'已恢复本轮手选和例外，请重新检查。':'已恢复暂存的偏好和选择。锁定分配结果、模型授权与保存确认需重新操作。'}</p>}
      {trial.fallback&&<p role="status">{trial.fallback}</p>}
      {unchanged&&<DrawingReview context={context} report={trial.report} advice={busy&&advice?.pending?null:advice} single={single} anchor={adviceAnchor}
        onPick={applyCompared} onScope={check}/>}
      <SharedDecisions items={trial.report?.shared} {...{untouched,choices,available,unchanged,transfer}} onPick={applyCompared}/>
      <TeachingAdvice context={context} plan={transfer} onPick={applyCompared} anchor={teachingAnchor}/>
      {!expectedHead&&unchanged&&trial.report?.refinements?.map(item=><section className="drawing-review" key={item.turn}>
        <strong>第 {item.turn} 轮 · {item.label} · 唯一还原 {item.after} / {records.length}</strong>
        <Mol smiles={item.core} xSites={item.x_sites} monochrome alt={'局部调整 '+item.turn}/>
        <p>{item.reason}</p>
        <p>本轮新增 {item.recovered_ids.join('、')}。其余待处理 {item.remaining.join('、')||'无'}。</p>
        <button className="button secondary small" type="button" onClick={()=>retryCore(item.core,true,item.atom_choices)}>用第 {item.turn} 轮方案重新预览整批</button>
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
      {auto.length>0&&<AutomaticMatches labels={result.site_labels} assignments={result.auto} records={byId} ids={auto}
        excluded={excluded} undo={undo} onExclude={exclude}/>}
      {protectedIds.length>0&&<details className="drawing-list">
        <summary>受保护，保留原拆分结果（{protectedIds.length}）</summary>
        {protectedIds.join('、')}
        <p>已锁定的编号如需修改，请先在分子追溯中解锁。</p>
      </details>}
      {pending.length>0&&<details className="drawing-list">
        <summary>尚无可用拆分方式（{pending.length}）</summary>
        {pending.map(({id,reason},i)=><p key={i}>{id} · {reason}</p>)}
      </details>}
      {undoable.length>0&&<details className="drawing-list">
        <summary>撤回上次的拆分示例并恢复原拆分结果{undo.size>0&&'（已选 '+undo.size+' 条）'}</summary>
        <div className="drawing-checks">{undoable.map(id=><label key={id}>
          <input type="checkbox" checked={undo.has(id)} onChange={()=>{setUndo(toggle(undo,id));setError('')}}/>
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
      {positions.length>0&&<div className="drawing-family">
        <PositionChoices {...{positions,position,matching,individual,available}} preselected={individual===initial}
          onChange={value=>{setPosition(value);setError('')}}/>
        {affected.length>0&&<strong>按此位置选择 {affected.length} 条</strong>}
        {individual!==taught&&(individual.size>0||taught.size>0)&&<button className="text-button" type="button"
          onClick={()=>{setIndividual(taught);setExamples(new Map());setError('')}}>
          {individual===initial?'撤销本轮预选，保留上次的拆分示例':'撤销本次逐类和逐条调整'}
        </button>}
      </div>}
      {!!menu.length&&<DrawingComparison key={JSON.stringify(base)} records={byId} {...{path,trial,base,menu,busy,setBusy}}
        onPick={applyCompared}/>}
      {families.length>8&&<div className="drawing-filters">
        <Field label="按编号查找要核对的类">
          <input type="search" value={filter} onChange={e=>setFilter(e.target.value.trim())}/>
        </Field>
        {(pendingOnly||remaining.size>0)&&<label className="check-inline"><input type="checkbox" checked={pendingOnly}
          onChange={event=>setPendingOnly(event.target.checked)}/>仅看待选（{remaining.size} 条）</label>}
      </div>}
      {families.map((family,index)=>family.ids.some(id=>id.includes(filter)&&(!pendingOnly||remaining.has(id))) ?
        <DrawingFamily labels={result.site_labels} key={family.key} {...{family,index,choices,excluded,undo,untouched,remaining}}
          initiallyOpen={index===firstOpen} records={byId} onChoose={choose} onExclude={exclude}/> : null)}
      {pendingOnly&&!remaining.size&&<p>已没有待选拆分方式。取消筛选可复查原有选择。</p>}
    </section>
    <div className="drawing-footer">
      {error&&<div role="alert" className="alert error">{error}</div>}
      <div>
        {count+undo.size>0&&<strong>拟采用 {count} 条{undo.size>0&&' · 撤回 '+undo.size+' 条'}</strong>}
        {!!suggestedCount&&<button type="button" className="text-button" onClick={()=>focusSection(adviceAnchor)}>
          查看建议 · {suggestedCount} 条
        </button>}
        {!busy&&!count&&!undo.size&&!suggestedCount&&<span>{remaining.size ? '请先选择拆分方式' : '尚未选用本图取值'}</span>}
        {transfer&&<button type="button" className="text-button" onClick={()=>focusSection(teachingAnchor)}>可按示例批量应用 {transfer.ids.length} 条 · 查看</button>}
        {manual>0&&<label className="check-inline">
          <input type="checkbox" checked={lock} onChange={e=>{setLock(e.target.checked);setError('')}}/>
          锁定本次选择的 {manual} 条分配结果
        </label>}
      </div>
      <div className="chips">
        {scratch&&<button type="button" className="button secondary" onClick={()=>saveProgress(progress.current)}
          title="只暂存到当前账号和基础稿，不提交版本，不锁定分配结果或保存模型授权">暂存并关闭</button>}
        <button type="button" className={'button '+(ready?'secondary':'primary')}
          disabled={!count&&!undo.size&&(!expectedHead||(!excludedIds.length&&!released.length))} onClick={()=>check()}>保存前检查改动</button>
        {ready&&<button type="button" className="button primary" onClick={()=>save(true)}>确认保存拆分结果</button>}
      </div>
    </div>
    {preview&&<DecisionDialog title="确认整批拆分" busy={!!busy} pending={busy} onBack={()=>setPreview(null)}>
      <p>当前草稿尚未修改。确认后将生成新版本。</p>
      <div className="core-options"><section>
        {!!chosenPlan.pinned_count&&<strong>同时固定选中骨架 {chosenPlan.pinned_count} 处，后续改稿将核对其原子与连接。</strong>}
        {preview.strict.scope_label&&<strong>整批将改为{preview.strict.scope_label}</strong>}
        {!!preview.strict.released_ids?.length&&<p>取消排除 {preview.strict.released_ids.join('、')}</p>}
        <DrawingSummary summary={preview.strict.drawing_summary}/>
        {preview.limited&&<div className="notice">
          <strong>自由组合会产生{!preview.limited.original_complete&&'至少'} {preview.limited.original_extras} 个额外结构</strong>
          <p>如只保护已列搭配，可在本次保存时写入以下限定。每个编号的分配结果保持不变，限定后已核完整个范围，额外结构为 0。</p>
          {preview.limited.limit_paragraphs.map((item,i)=><p key={i}>{item.text}</p>)}
          <label><input type="checkbox" checked={useLimited} disabled={!!busy||planBlocked(preview.limited)}
            onChange={event=>setUseLimited(event.target.checked)}/> 仅保留已列组合，写入取代基组合限制</label>
        </div>}
        <SaveImpact item={chosenPlan}/>
        {affected.length>0&&<p>其中 {affected.length} 条按位置统一选择，{rule.title}。</p>}
        {!!preview.strict.applied_ids?.length && <details>
          <summary>本次采用的编号（{preview.strict.applied_ids.length}）</summary>
          {preview.strict.applied_ids.join('、')}
        </details>}
        {!!excludedIds.length && <details><summary>排除例外（{excludedIds.length}）</summary>{excludedIds.join('、')}</details>}
        {!!undo.size && <span>撤回上次的拆分示例并恢复原拆分结果 {[...undo].join('、')}</span>}
        {lock&&manual>0&&<strong>同时锁定 {manual} 条人工选择的分配结果。</strong>}
        {saveError&&<span className="field-error" role="alert">{saveError}</span>}
      </section></div>
      <div className="modal-footer">
        <button type="button" className="button secondary" data-initial-focus disabled={!!busy} onClick={()=>setPreview(null)}>返回选择</button>
        <button type="button" className="button primary" disabled={!!busy||planBlocked(chosenPlan)} onClick={()=>save()}>
          {busy?'正在保存…':useLimited?'确认按已列组合保存':'确认保存新版本'}
        </button>
      </div>
    </DecisionDialog>}
  </>
}

function choiceSummary(draft) {
  const undo = new Set(draft.undo_ids)
  const excluded = new Set(draft.excluded_ids.filter(id=>!undo.has(id)))
  const active = draft.individual.filter(([id])=>!excluded.has(id)&&!undo.has(id))
  const count = active.filter(([,value])=>value).length
  return ['逐条选择 '+count+' 条','排除 '+excluded.size+' 条',undo.size?'撤回 '+undo.size+' 条':null,
    active.length>count?'暂不采用 '+(active.length-count)+' 条':null,
    draft.position?'另有跨类位置选择':null].filter(Boolean).join('，')
}

function DrawingDialog({root,batchId,expectedHead,records,formulas,openEditor,onSaved,onClose,disabled,autoAdvice,initialFormula,selectedFormula,saveIdea,structureLocks,canvas}) {
  const [instruction,setInstruction] = useState('')
  const pendingAdvice = useRef(null)
  useEffect(()=>()=>pendingAdvice.current?.abort(),[])
  const [allowAdvice,setAllowAdvice] = useState(!!autoAdvice)
  // Persist an opaque job reference for this tab. Do not cache structures, free text or transfer consent.
  const resumeKey = JSON.stringify(['drawing',root,batchId,expectedHead])
  const [resumeId,setResumeId] = useState(()=>{
    try { return sessionStorage.getItem(resumeKey) } catch { return null }
  })
  const [resuming,setResuming] = useState(false)
  const [scratch,setScratch] = useState(null)
  const [restored,setRestored] = useState(null)
  const progress = useRef(null)
  const panel = useRef(null)
  const [editing,setEditing] = useState(false)
  const [closing,setClosing] = useState(null)
  const [overwrite,setOverwrite] = useState(null)
  const [stashError,setStashError] = useState('')
  const [previous,setPrevious] = useState(null)
  const [core,setCore] = useState(selectedFormula?.core || '')
  const [sourceGroup,setSourceGroup] = useState(selectedFormula?.name)
  const [atoms,setAtoms] = useState(()=>groupAtoms(selectedFormula))
  const [pins,setPins] = useState(()=>canvas?.pins||[])
  const [release,setRelease] = useState(null)
  const [jobId,setJobId] = useState(null)
  const [available,setAvailable] = useState(false)
  const [trial,setTrial] = useState(null)
  const [original,setOriginal] = useState(null)
  usePreviewTicket(trial?.report?.preview_id)
  usePreviewTicket(original?.trial?.report?.preview_id)
  const [busy,setBusy] = useState('')
  const [error,setError] = useState('')
  const path = root+'/batches/'+batchId+'/drawing'

  useEffect(()=>{
    // Suppress only the key's native dismissal. Otherwise Edge closes the new
    // confirmation with the same Escape that opened it from the drawing modal.
    function protectConfirmation(event) {
      if (event.key==='Escape' && !document.querySelector('dialog[open]') &&
          (trial ? progress.current : previous)?.dirty) event.preventDefault()
    }
    document.addEventListener('keydown',protectConfirmation)
    return ()=>document.removeEventListener('keydown',protectConfirmation)
  },[trial,previous])

  useLayoutEffect(()=>{
    if (trial) {
      setEditing(false)
      panel.current?.closest('.modal')?.scrollTo(0,0)
    }
  },[trial?.jobId])

  function requestClose() {
    if (busy?.stop) busy.stop()
    else if (busy&&!jobId) return
    const current = trial ? progress.current : previous
    if (!current?.dirty) return onClose()
    if (jobId) {
      setJobId(null)
      setBusy('')
    }
    setStashError('')
    setClosing(current)
  }

  async function saveProgress(state,confirmOverwrite=false) {
    if (busy||!scratch||scratch.unavailable) return
    const {draft,fromScratch} = state
    const saved = scratch.draft
    const byId = new Map(draft.individual)
    if (!confirmOverwrite && !fromScratch && saved && (
      saved.job_id!==draft.job_id ||
      (saved.instruction && saved.instruction!==draft.instruction) ||
      (saved.position && saved.position!==draft.position) ||
      saved.individual.some(([id,value])=>byId.get(id)!==value) ||
      saved.excluded_ids.some(id=>!draft.excluded_ids.includes(id)) ||
      saved.undo_ids.some(id=>!draft.undo_ids.includes(id))
    )) {
      setClosing(null)
      setOverwrite(state)
      return
    }
    setOverwrite(null)
    setBusy('正在暂存选择…')
    setError('')
    setStashError('')
    try {
      await api(path+'/draft',{method:'POST',body:{...draft,previous_token:scratch.token}})
      onClose()
    } catch (e) {
      if (closing) setStashError(e.message)
      else setError(e.message)
    } finally { setBusy('') }
  }

  const localSelection = state=>({...state.draft,fromScratch:state.fromScratch,local:true})

  useEffect(()=>{
    let active=true
    api(path+'/draft').then(saved=>{
      if (active&&(!saved.draft||saved.draft.expected_head===expectedHead)) setScratch(saved)
    }).catch(()=>{ if (active) setScratch({unavailable:true}) })
    return ()=>{active=false}
  },[path,expectedHead])

  useEffect(()=>{
    if (!jobId) return
    let active = true
    let timer
    async function read() {
      try {
        const job = await api(root+'/jobs/'+jobId)
        if (!active) return
        if (job.status==='running'||job.status==='queued') {
          timer = setTimeout(read,600)
          return
        }
        if (job.status!=='done'||!job.result) throw new Error(job.error || '整批拆分未完成。')
        const base = {expected_head:expectedHead,job_id:jobId}
        // The server fingerprints the batch, version, base revision and formula in the job.
        // A different job or different preference must not silently inherit option keys.
        const same = !resuming&&previous?.draft.job_id===jobId&&previous.draft.instruction===instruction.trim()
        const task = {jobId,restored:same?localSelection(previous):restored,result:job.result,available,instruction:instruction.trim()}
        const canSuggest = !resuming&&!same&&available&&autoAdvice&&allowAdvice
        if (canSuggest&&!task.instruction&&job.result.families.some(f=>f.options.some(o=>o.suggested_ids?.length))) {
          prepareAI('chain')
        }
        setBusy('本机正在核对分配结果和权利要求覆盖范围…')
        try {
          task.report = await api(path+'/assist',{method:'POST',body:{...base,instruction:instruction.trim()}})
        } catch (e) {
          if (e.status===409 || e.status===403) throw e
          task.fallback = '自动检查未完成，已保留原始候选。请点击「保存前检查改动」。'
        }
        if (!active) return
        const family = task.report?.follow_up
        if (resuming) {
          setPins(job.result.pins||[])
          setCore(job.result.core)
          setAtoms(Object.entries(job.result.atom_choices||{}).map(([k,v])=>k+'='+v.join('/')).join('；'))
        }
        if (canSuggest&&family) {
          const controller = new AbortController()
          pendingAdvice.current = controller
          // Progress can replace the trial object. Only this pending request owns its advice.
          const update = advice=>setTrial(current=>current?.advice?.stop===stop?{...current,advice}:current)
          const stop = ()=>{
            controller.abort()
            update({note:'已停止等待，后续建议不会填入。'})
          }
          const discard = ()=>{controller.abort();update(null)}
          task.advice = {pending:true,stop,discard}
          previewRequest(path+'/compare',{
            ...base, family, selections:task.report.selections, excluded_ids:job.result.excluded_ids,
            instruction:instruction.trim(),use_model:true,model_mode:'multi',include_structures:false,interpret:true,
          },controller.signal,message=>update({...task.advice,message})).then(reply=>{
            if (!controller.signal.aborted) update({...reply,family})
          }).catch(()=>{
            if (!controller.signal.aborted) update({note:'建议未能取得，保留本机核对结果。'})
          }).finally(()=>{
            if (pendingAdvice.current===controller) pendingAdvice.current=null
          })
        }
        if (same||resuming) setPrevious(null)
        setTrial(task)
      } catch (error) {
        if (active) setError(error.message)
      }
      if (active) {
        setJobId(null)
        setBusy('')
      }
    }
    read()
    return ()=>{active=false;clearTimeout(timer)}
  },[root,jobId,available,path,expectedHead,instruction,allowAdvice,resuming,autoAdvice,restored,previous])

  function remember() {
    if (trial) setPrevious(progress.current?.changed ? progress.current : null)
    pendingAdvice.current?.abort()
  }

  function recover(draft) {
    pendingAdvice.current?.abort()
    setTrial(null)
    setOriginal(null)
    setResuming(true)
    setRestored(draft)
    setAllowAdvice(false)
    setInstruction(draft.instruction)
    setError('')
    setBusy('正在恢复暂存选择…')
    setJobId(draft.job_id)
  }

  function change(setter,value) {
    remember()
    setOriginal(null)
    setter(value)
    setTrial(null)
    setError('')
  }

  function draw(sample) {
    try {
      const choices = sample ? {} : atomChoices(atoms)||{}
      const sites = Object.keys(choices).length
      if (sites>12 || Object.keys(choices).some((_,index)=>!choices['X'+(index+1)])) {
        throw new Error('请从 X1 开始连续设置原子变量，最多 12 个。')
      }
      const currentGroup = !sample && !trial && !previous &&
        formulas?.find(g=>g.name===sourceGroup&&g.core===core.trim()&&groupAtoms(g)===atoms)
      openEditor(sample?.key || core.trim(),async({smiles,choices,pins:nextPins,lockGroup},checkCanvas)=>{
        if (lockGroup) {
          checkCanvas?.()
          const result = await api(path+'/locks',{method:'POST',body:{
            expected_head:expectedHead,group:lockGroup,pins:nextPins,
          }})
          await onSaved(result)
          return
        }
        const nextAtoms = atomText(choices)
        await run(smiles,false,nextAtoms,nextPins,true)
        setOriginal(null)
        setCore(smiles)
        setAtoms(nextAtoms)
        setPins(nextPins)
      },{
        title:'绘制整批通式',formulaInput:true,formulaXSites:sites||null,
        batchChoices:choices,representativeId:sample?.id,submitLabel:'按此通式预览拆分',
        batchPins:pins,lockGroup:currentGroup?.name,
      })
    } catch (error) { setError(error.message) }
  }

  // Reuse the same editor, constraints and submission path for direct entry.
  const initialCanvas = useRef(canvas)
  useEffect(()=>{
    if (!initialCanvas.current) return
    const {sample,match} = initialCanvas.current
    initialCanvas.current = null
    if (match) run()
    else draw(sample)
  },[])

  function reuse(group) {
    if (!group) return
    setSourceGroup(group.name)
    setAtoms(groupAtoms(group))
    change(setCore,group.core)
  }

  function retryCore(value,probe=false,choices=null) {
    change(setCore,value)
    const nextAtoms = choices ? atomText(choices) : atoms
    if (probe) {
      setOriginal({core,atoms,trial:trial?.advice?.pending?{...trial,advice:null}:trial})
      setAtoms(nextAtoms)
      setAllowAdvice(false)
    }
    run(value,probe,nextAtoms)
  }

  async function run(value=core,probe=false,atomText=atoms,pending=pins,fromEditor=false) {
    remember()
    setError('')
    setTrial(null)
    setBusy(`本机正在拆分并还原 ${records.length} 条分子…`)
    try {
      const job = await api(path,{method:'POST',body:{
        core:value.trim(), expected_head:expectedHead, atom_choices:atomChoices(atomText),
        ...(pending?.length?{pins:pending}:{}),
        ...(instruction.trim()?{check_cut_preference:true}:{}),
      }})
      if (!job.job_id) throw new Error('未收到整批拆分任务编号，请重新预览。')
      setRestored(null)
      setResuming(false)
      // A local probe must not overwrite the original drawing's resume reference.
      if (!probe) {
        setResumeId(job.job_id)
        try { sessionStorage.setItem(resumeKey,job.job_id) } catch { /* storage is optional */ }
      }
      setAvailable(!!job.ai_available)
      if (!probe&&job.ai_available&&autoAdvice&&allowAdvice&&instruction.trim()) prepareAI('chain')
      setJobId(job.job_id)
    } catch (error) {
      setBusy('')
      if (fromEditor) throw error
      setError(error.message)
    }
  }

  return <Modal wide title="自定义通式并批量拆分" onClose={requestClose} pending={!closing&&!overwrite&&busy}>
    <fieldset ref={panel} className="batch-drawing" disabled={!!busy||disabled}>
      {trial&&<div className="drawing-edit-bar">
        <span>{expectedHead?'按现稿重拆':'首次拆分'} · {records.length} 条输入 · 尚未保存</span>
        {saveIdea?.(trial.jobId,expectedHead)}
        <button type="button" className="text-button" aria-expanded={editing} onClick={()=>setEditing(!editing)}>
          <Pencil size={14}/>{editing?'收起通式和偏好':'修改通式和偏好'}
        </button>
      </div>}
      <div className="drawing-inputs" hidden={!!trial&&!editing}>
      <p>绘制、输入或选择通式，预览 {records.length} 个分子的拆分结果。确认保存前，当前草稿保持不变。</p>
      {!!structureLocks?.length&&<details className="drawing-pins">
        <summary>已锁定 {structureLocks.length} 处骨架</summary>
        <p>修改时须保留高亮选区。解除后可在新版本中调整，不会修改原稿。</p>
        {structureLocks.map(({id,reference:pin,ids},index)=><div key={id}>
          <Mol smiles={pin.core} xSites={pin.x_sites} atoms={pin.atoms} compact alt={'骨架锁 '+(index+1)}/>
          <span>骨架锁 {index+1} · {ids.length} 条分子</span>
          {!trial&&!previous&&<button type="button" className="text-button" onClick={()=>setRelease({id,index})}>
            解除骨架锁 {index+1}
          </button>}
        </div>)}
        {(trial||previous)&&<p>请先完成或退出本次预览，再重新打开后解除。</p>}
      </details>}
      {!!pins.length&&<details className="drawing-pins">
        <summary>本次预览保留 {pins.length} 处选区</summary>
        {pins.map((pin,index)=><div key={index}>
          <Mol smiles={pin.core} xSites={pin.x_sites} atoms={pin.atoms} compact alt={'待固定的骨架 '+(index+1)}/>
          <button type="button" className="text-button" onClick={()=>change(setPins,pins.filter((_,i)=>i!==index))}>
            取消选区 {index+1} 的锁定
          </button>
        </div>)}
      </details>}
      {initialFormula&&!core&&!trial&&<button type="button" className="button secondary small"
        onClick={()=>reuse(initialFormula)}>继续核对 {initialFormula.name}</button>}
      {formulas?.length>0&&<Field label="选择已有通式"><select value="" onChange={e=>reuse(formulas[Number(e.target.value)])}>
        <option disabled value="">选择本稿中的通式</option>
        {formulas.map((group,i)=><option key={group.name} value={i}>{group.name}</option>)}
      </select></Field>}
      {scratch?.unavailable&&<p role="status">暂存服务不可用，可以继续预览和保存前检查。</p>}
      {scratch?.draft&&!trial&&!core&&!busy&&<div>
        <button type="button" className="button secondary small" onClick={()=>recover(scratch.draft)}>恢复暂存的选择</button>
        <p>暂存{choiceSummary(scratch.draft)}。仅恢复当前账号在本稿暂存的偏好和选择，不会发送模型请求。</p>
      </div>}
      {resumeId&&!trial&&!core&&!busy&&<div>
        <button type="button" className="button secondary small" onClick={()=>{
          setResuming(true)
          setAllowAdvice(false)
          setRestored(null)
          setInstruction('')
          setError('')
          setBusy('正在恢复本机预览…')
          setJobId(resumeId)
        }}>恢复上次通式和候选</button>
        <p>恢复本标签页上次提交的图和本机候选。未保存的偏好、勾选和模型请求不会重放。</p>
      </div>}
      <div className="drawing-input">
        <Field label="整批通式 SMILES">
          <input className="mono" maxLength={4000} autoFocus value={core}
            placeholder="支持 [*:1]、R1 或 *，也可以在画布中绘制"
            onChange={e=>change(setCore,e.target.value)}/>
        </Field>
        <button type="button" className="button secondary" onClick={()=>draw()}><Pencil size={15}/>绘制通式</button>
        <button type="button" className="button primary" disabled={!core.trim()} title={!core.trim()?'请先填写通式或在画布中绘制':undefined} onClick={()=>run(core,!!original)}>预览批量拆分结果</button>
      </div>
      <RepresentativeInput records={records} onDraw={draw} replacing={!!(core||atoms)}/>
      <Field label="拆分要求（选填）">
        <input value={instruction} maxLength={300} placeholder="例如 R1 为亚甲基，R2 为单键直连"
          onChange={e=>change(setInstruction,e.target.value)}/>
      </Field>
      {autoAdvice&&<label className="check-inline">
        <input type="checkbox" checked={allowAdvice} onChange={e=>change(setAllowAdvice,e.target.checked)}/>
        本机无法判定时允许向 WorkBuddy 发送偏好原文、匿名切口特征与拆分示例统计。不会自动附上结构式，请勿填写机密信息。
      </label>}
      <details className="drawing-atoms">
        <summary>原子变量 X（选填）</summary>
          <p>在画布选中原子即可设置 X 位。也可在通式中用 [cH:1] 标记 X1，手动填写取值。多位用分号分隔，如 X1=CH/N；X2=O/S。</p>
        <Field label="X 位取值">
          <input className="mono" maxLength={250} value={atoms} placeholder="X1=CH/N；X2=O/S"
            onChange={e=>change(setAtoms,e.target.value)}/>
        </Field>
      </details>
      </div>
      {previous&&!busy&&!trial&&<div className="drawing-review" role="status">
        修改前的选择仅在本窗口保留。{choiceSummary(previous.draft)}。
        <button type="button" className="text-button" onClick={()=>recover(localSelection(previous))}>撤销修改并恢复选择</button>
      </div>}
      {original&&<div>
        <button type="button" className="button secondary small" onClick={()=>{
          change(setCore,original.core)
          setAtoms(original.atoms)
          setTrial(original.trial)
        }}>返回原通式</button> 补位仅在本机预览，返回将放弃本次补位选择。
      </div>}
      {!trial&&error&&<div role="alert" className="alert error">{error}</div>}
      {trial&&<DrawingResults key={trial.jobId} progress={progress} scratch={scratch?.unavailable?null:scratch} saveProgress={saveProgress} retryCore={retryCore} {...{trial,records,path,expectedHead,onSaved,busy,setBusy,error,setError}}/>}
    </fieldset>
    {closing&&<DecisionDialog title="还有未暂存的选择" className="drawing-exit" busy={!!busy} pending={busy} onBack={()=>setClosing(null)}>
      <p>{!trial&&'修改前的预览中，'}{choiceSummary(closing.draft)}。</p>
      <p>暂存保留预览时的偏好、选区和选择，不生成版本。锁定设置、AI 授权和未预览的修改不会保留。</p>
      {scratch?.unavailable&&<p role="alert">暂存服务不可用。可以继续核对并另存新版本。</p>}
      {!!stashError&&<p role="alert" className="field-error">{stashError} 本次选择仍在窗口中。</p>}
      <div className="modal-footer">
        <button type="button" className="text-button" disabled={!!busy} onClick={onClose}>放弃选择</button>
        <button type="button" className="button secondary" data-initial-focus disabled={!!busy} onClick={()=>setClosing(null)}>继续核对</button>
        <button type="button" className="button primary" disabled={!!busy||!scratch||scratch.unavailable}
          onClick={()=>saveProgress(closing)}>{busy?'正在暂存…':trial?'暂存并关闭':'暂存修改前的选择并关闭'}</button>
      </div>
    </DecisionDialog>}
    {release&&<DecisionDialog title="解除骨架锁" busy={!!busy} pending={busy} onBack={()=>setRelease(null)}>
      <p>将解除骨架锁 {release.index+1} 并另存版本。其他骨架锁和已确认的分子拆分结果保持不变，当前未提交的图和偏好不会写入。</p>
      <div className="modal-footer">
        <button type="button" className="button secondary" data-initial-focus disabled={!!busy} onClick={()=>setRelease(null)}>返回</button>
        <button type="button" className="button primary" disabled={!!busy} onClick={async()=>{
          setBusy('正在保存新版本…')
          try {
            const result=await api(path+'/locks',{method:'POST',body:{expected_head:expectedHead,release:release.id}})
            await onSaved(result)
          } catch (e) { setError(e.message);setRelease(null) }
          finally { setBusy('') }
        }}>确认解除并另存</button>
      </div>
    </DecisionDialog>}
    {overwrite&&<DecisionDialog title="覆盖已有暂存？" className="drawing-exit" busy={!!busy} pending={busy} onBack={()=>setOverwrite(null)}>
      <p>原暂存包含{choiceSummary(scratch.draft)}。</p>
      <p>本次将暂存{choiceSummary(overwrite.draft)}。</p>
      {scratch.draft.job_id!==overwrite.draft.job_id&&<p>两次预览的任务不同。</p>}
      {scratch.draft.instruction!==overwrite.draft.instruction&&<p>拆分偏好已改变。</p>}
      <p>每份基础稿只保留你的一份暂存。覆盖后无法恢复原暂存，草稿版本不变。</p>
      <div className="modal-footer">
        <button type="button" className="button secondary" data-initial-focus onClick={()=>setOverwrite(null)}>返回选择</button>
        <button type="button" className="button primary" onClick={()=>saveProgress(overwrite,true)}>确认覆盖并关闭</button>
      </div>
    </DecisionDialog>}
  </Modal>
}

export default function BatchDrawing({root,batchId,revisionId,records,formulas,openEditor,onSaved,disabled,autoAdvice,initialFormula,drawingRef,saveIdea,structureLocks}) {
  const [opened,setOpened] = useState(null)
  const expectedHead = revisionId || null
  const source = JSON.stringify([root,batchId,expectedHead])
  const blocked = disabled||!batchId||!records?.length
  const close = ()=>setOpened(current=>current===opened ? null : current)
  useEffect(()=>setOpened(current=>current?.source===source ? current : null),[source])
  useImperativeHandle(drawingRef,()=>({
    openCanvas(sample,group,pins=[]) {
      if (!blocked) setOpened({source,group,canvas:{sample,pins}})
    },
    openBlank() {
      if (!blocked) setOpened({source})
    },
    openFormula(group,match=false,pins=[]) {
      if (blocked || !group?.core) return
      setOpened(current=>current?.source===source ? current : {source,group,canvas:match?{match,pins}:null})
    },
  }),[blocked,source])
  return <>
    {opened?.source===source&&<DrawingDialog key={source} selectedFormula={opened.group} canvas={opened.canvas}
      {...{root,batchId,expectedHead,records,formulas,openEditor,disabled,autoAdvice,initialFormula,saveIdea,structureLocks}} onClose={close}
      onSaved={async result=>{close();await onSaved(result)}}/>}
  </>
}

import React, { useEffect, useId, useRef, useState } from 'react'
import { ArrowRight, Atom, ChevronLeft, ChevronRight, Check, ChevronDown, CircleAlert, Code2, Download, FileText, FlaskConical, Layers, Pencil, Plus, Trash2, ZoomIn } from 'lucide-react'
import { api, fileUrl, issueName, kindName, shortId, stageName } from './api'
import { ActionStatus, Badge, Busy, Empty, Field, Modal, Mol } from './common'
import FormulaSubstituents from './FormulaSubstituents'
import Stage1Overview, { scopeWarnings } from './Stage1Overview'
import './Stage1Workspace.css'
import ScopedDecomposition from './ScopedDecomposition'
import BatchDrawing from './BatchDrawing'
import { DrawingSummary } from './DrawingReview'
import GenerationProgress from './GenerationProgress'
import InputAssignmentTrace from './InputAssignmentTrace'
import { AssignmentDecisions } from './AssignmentDecisions'
import { LinkedRCombo, LinkedRDialog, LinkedRGuide, linkedROptions, useLinkedRSites } from './LinkedRChoices'
import Stage1ClaimPreview from './Stage1ClaimPreview'
import { applyConfirmedChange, migrationNotes, useStage1Save } from './Stage1Save'
import TotalFormulaComparison, { AssistedFormulaControls } from './TotalFormulaComparison'
import ModelDesignChoices from './ModelDesignChoices'

const defaultClaim = () => ({id:'C1', parent:null, title:'', text:'', groups:null, combinations:{}})
const uniqueCombos = group => [...new Map((group.combinations ?? Object.values(group.assignments))
  .map(parts => [JSON.stringify([...parts].sort()),parts])).values()]
const copy = value => JSON.parse(JSON.stringify(value))
const atomSiteCount = group => group?.x_sites ?? (group?.x1 ? 1 : 0)
const hasVariables = group => atomSiteCount(group) > 0 || /\[(?:\d+)?\*:\d+\]/.test(group.core)

function drawingFollowUp(summary,groups) {
  if (!summary) return null
  const {rows,applied}=summary
  const pending=rows.filter(r=>r.status==='undecided').length
  const excluded=rows.filter(r=>r.status==='excluded').length
  const unmatched=rows.filter(r=>r.status==='unmatched').length
  if (!pending&&!excluded&&!unmatched) return null
  // A group can be renamed. Only a unique owner of all applied rows identifies this drawing.
  const ids=new Set(rows.filter(r=>r.status==='automatic'||r.status==='selected').map(r=>r.id))
  const owners=groups.filter(g=>Object.keys(g.assignments).some(id=>ids.has(id)))
  const formula=owners.length===1&&ids.size===applied&&[...ids].every(id=>Object.hasOwn(owners[0].assignments,id))
    ? owners[0] : undefined
  const text=[pending&&`切法待选 ${pending} 条`,excluded&&`排除例外 ${excluded} 条`,
    unmatched&&`暂未匹配 ${unmatched} 条`].filter(Boolean).join(' · ')
  return {text,formula}
}

function moleculeChoices(records) {
  const identifiers = new Set(records.map(item=>item.id))
  return records.map(record=>{
    if (record.id && !record.problems.includes('duplicate_id')) return {value:record.id,record}
    let value = 'row:'+record.line
    while (identifiers.has(value)) value = '_'+value
    return {value,record}
  })
}

const linkedRepairIssueCodes = new Set([
  'missing_sites','assignment_not_allowed','chain_domain','mapping_ambiguous','mapping_limit','mapping_unavailable',
])
const linkedRepairStatuses = new Set(['rebuild_failed','rebuild_mismatch'])

function LinkedCutSuggestionButton({group,issues,assignments,onClick}) {
  const repairable=issues.some(item=>linkedRepairIssueCodes.has(item.code))||
    assignments.some(item=>linkedRepairStatuses.has(item.status))
  const layout=useLinkedRSites(repairable ? group?.core : null)
  if (!repairable||!layout?.sites||layout.error||!Object.keys(layout.sites).length) return null
  return <button type="button" className="button secondary small" onClick={onClick}>查看切法建议</button>
}

// Give each input row one primary reason. Preserve every diagnostic in its detail.
function groupFindings(rows, repairGroupFor, draft) {
  const formulas=new Map(draft?.body.filter(block=>block.kind==='formula').map(block=>[block.group,block]))
  const groups=new Map()
  for (const row of rows) {
    const group=repairGroupFor(row)
    const issues=row.validationIssues||[]
    const issue=issues.find(entry=>entry.code==='missing_sites')||issues[0]
    const failed=row.validationAssignments?.find(entry=>linkedRepairStatuses.has(entry.status))
    const name=group?.name || issue?.group || failed?.group || row.group
    const formula=formulas.get(name)
    const sites=(issue?.sites||[]).map(site=>/^R\d+$/.test(site)?formula?.site_labels?.[site.slice(1)]||site:site)
    const first=row.reasons?.[0]||row.reason
    const reason=group?.partial_evidence?.[row.id]?.reason || (issue?.code==='missing_sites' ? `${sites.join('、')} 缺少取值` :
      issue?.reason || (failed?.status==='rebuild_mismatch'?'回拼结构与原分子不一致':
        failed?'无法按当前取值回拼':issueName[first]||first||'漏覆盖'))
    const linked=Boolean(group && (formula?.linked_chain||formula?.linked_graph) &&
      (formula.linked_r_pending || failed || issues.some(entry=>linkedRepairIssueCodes.has(entry.code))))
    const checkCore=group && !formula?.linked_r && issue?.code==='missing_sites'
    const key=JSON.stringify([name,issue?.code,sites,reason,!!group,linked])
    if (!groups.has(key)) groups.set(key,{key,name,reason,group,linked,checkCore,rows:[]})
    groups.get(key).rows.push(row)
  }
  return [...groups.values()].sort((a,b)=>b.rows.length-a.rows.length)
}

function commonAtomValues({group,rows}) {
  if (rows.length<2 || !atomSiteCount(group)) return []
  const parts=rows.map(row=>group.assignments?.[row.id]).filter(Array.isArray)
  if (parts.length!==rows.length || !parts.length) return []
  return parts[0].filter(part=>/^X\d+=/.test(part) && parts.every(combo=>combo.includes(part)))
}

function CoreReview({item, parentPath, onEdit, onRestore, onClose}) {
  const [prior,setPrior]=useState(null)
  const [error,setError]=useState(false)
  const {group,rows}=item
  const shared=commonAtomValues(item)
  useEffect(()=>{
    if (!parentPath) return
    let active=true
    api(parentPath+'?preview_only=true')
      .then(result=>{if(active) setPrior(result)})
      .catch(()=>{if(active) setError(true)})
    return ()=>{active=false}
  },[parentPath])
  const previous=prior?.revision.data.groups.find(entry=>entry.name===group.name)
  const previousIds=new Set(prior?.job.result?.verified_ids)
  const matched=rows.filter(row=>previousIds.has(row.id)).length
  const compare=previous && previous.core!==group.core
  return <Modal title="核对母核与变量" wide onClose={onClose}>
    <div className="dialog-form">
      <p><strong>{group.name} · {item.reason}（{rows.length} 条）</strong>
        {shared.length>0&&`，这些分子的已填取值均包含 ${shared.join('、')}。`}</p>
      <p>请检查缺少取值的位点是否适用于这组分子。修改母核并保存后，系统会重新核算整组分子。</p>
      {parentPath&&!prior&&!error&&<Busy>正在对比上个版本…</Busy>}
      {error&&<p role="alert">上个版本暂时无法读取，仍可编辑当前母核。</p>}
      <div className="review-cores">
        {compare&&<div><strong>上个版本</strong>
          <Mol smiles={previous.core} xSites={atomSiteCount(previous)} alt="上个版本的母核" monochrome/></div>}
        <div><strong>当前版本</strong>
          <Mol smiles={group.core} xSites={atomSiteCount(group)} alt="当前版本的母核" monochrome/></div>
      </div>
      {prior&&<p>这 {rows.length} 条中有 {matched} 条在上个版本回拼一致。恢复将把上个版本的全部通式和规则复制为新版本。</p>}
      <div className="modal-footer">
        <button type="button" className="button secondary" onClick={onClose}>关闭</button>
        {prior&&matched>0&&onRestore&&<button type="button" className="button secondary"
          onClick={()=>{onClose();onRestore(prior.revision)}}>恢复上个版本…</button>}
        <button type="button" className="button primary" onClick={()=>{onClose();onEdit(group)}}>编辑当前母核</button>
      </div>
    </div>
  </Modal>
}

function FindingGroup({item, onLinked, onCore, onRules, renderRow}) {
  const [open,setOpen]=useState(false)
  const {name,group,reason,linked,rows}=item
  return <section className="finding-group">
    <div className="finding-summary">
      <div><strong>{reason}</strong><span>{rows.length} 条</span>
        {name&&<small>{name}</small>}</div>
      {group&&(linked
        ? <button type="button" className="button secondary small" onClick={()=>onLinked(name)}>批量处理切分</button>
        : item.checkCore ? <button type="button" className="button secondary small" onClick={()=>onCore(item)}>核对母核与变量</button>
        : <button type="button" className="button secondary small" onClick={()=>onRules(name)}>检查本组规则</button>)}
      <button type="button" className="text-button" aria-expanded={open} onClick={()=>setOpen(!open)}>
        {open?'收起明细':'逐分子明细'} <ChevronDown size={14} aria-hidden="true"/>
      </button>
    </div>
    {open&&<div className="finding-members">{rows.map(renderRow)}</div>}
  </section>
}

export function RuleEditor({ initial, initialGroup, focusMoleculeId, data, stage, firstDraft, root, batchId, records, candidates, selectedRefs, existingRefs, onClose, onSubmit, openEditor, refresh }) {
  const [form,setForm] = useState(() => copy(initial))
  const [advanced,setAdvanced] = useState(false)
  const [raw,setRaw] = useState('')
  const [active,setActive] = useState(() => {
    const index=initial.groups.findIndex(group=>group.name===initialGroup)
    return index>=0 ? index : stage===1 ? Math.max(0,initial.groups.findIndex(hasVariables)) : 0
  })
  const [error,setError] = useState('')
  const [saving,setSaving] = useState(false)
  const [candidateMessage,setCandidateMessage] = useState('')
  const focusedAssignmentRef = useRef(null)
  const comparableCandidates = candidates.filter(item=>item.alternatives?.length)
  const group = form.groups[active]
  const focusedRecord = focusMoleculeId ? records.find(record=>record.id===focusMoleculeId) : null
  const focusedFragments = focusMoleculeId ? group?.assignments[focusMoleculeId] : null
  const linked = useLinkedRSites(group?.core)
  const sites = linked?.sites && Object.keys(linked.sites).length ? linked.sites : null
  const linkedListId = useId()
  const [anchor,setAnchor] = useState(null)
  const xSites = atomSiteCount(group)
  const coreLabel = xSites?'带 X 位和 R 位映射的骨架 SMILES':group?.core&&!hasVariables(group)?'固定结构 SMILES':'带 R 位映射的骨架 SMILES'
  const groupEntries = form.groups.map((item,index) => ({item,index}))
  const variableGroups = groupEntries.filter(({item})=>hasVariables(item))
  const fixedGroups = groupEntries.filter(({item})=>item.core && !hasVariables(item))
  const incompleteGroups = groupEntries.filter(({item})=>!item.core)
  const update = patch => setForm(old => ({...old, ...patch}))
  const changeGroup = patch => setForm(old => ({...old,groups:old.groups.map((g,i) => i === active ? {...g,...patch} : g)}))
  const changeClaim = (index, patch) => setForm(old => ({...old,claims:old.claims.map((claim,i)=>i===index?{...claim,...patch}:claim)}))
  const allNumbers = records.filter(r=>!r.problems.length).map(r=>r.id)
  const [assignment,setAssignment] = useState('')
  const [newCombo,setNewCombo] = useState('')
  const selectedCase = selectedRefs.filter(item=>item.kind==='case')
  const selectedSupport = selectedRefs.filter(item=>item.kind==='support')
  const knownRefs = new Map([...existingRefs, ...selectedRefs].map(item => [item.id,item]))
  const parts = text => text.split('|').map(item=>item.trim()).filter(Boolean)

  useEffect(()=>{
    if (focusMoleculeId) focusedAssignmentRef.current?.scrollIntoView({block:'center'})
  },[focusMoleculeId])

  function groupButton({item,index}, label) {
    return <button type="button" key={index} className={'chip '+(active===index?'selected':'')}
      aria-pressed={active===index} onClick={()=>{setActive(index);setAssignment('')}}>{label}</button>
  }

  function applySelection(inputIds, replacements) {
    if (form.claims.some(claim=>claim.groups!=null||Object.keys(claim.combinations??{}).length)) {
      throw new Error('草稿含手工限定的条款范围。请用高级规则编辑同步调整通式、组合及条款引用。')
    }
    const selected = new Set(inputIds)
    let preserved = false
    const remaining = form.groups.flatMap(item=>{
      const entries = Object.entries(item.assignments)
      const unselected = entries.filter(([id])=>!selected.has(id))
      if (unselected.length===entries.length && (entries.length||item.core||item.combinations?.length)) return [item]
      if (item.combinations?.length) preserved = true
      return unselected.length||item.combinations?.length ? [{...item,assignments:Object.fromEntries(unselected)}] : []
    })
    const names = new Set(remaining.map(item=>item.name))
    let index = 1
    const newGroups = replacements.map(item=>{
      while(names.has('重提通式 '+index)) index++
      return {...item,name:'重提通式 '+index++}
    })
    update({groups:[...remaining,...newGroups]})
    setActive(remaining.length)
    setAssignment(''); setNewCombo(''); setError('')
    return preserved
  }

  return <Modal title={firstDraft?'核对基础草稿':'编辑'+stageName[stage]+'规则'} pending={saving&&'正在核对并保存规则…'} onClose={()=>{if (!saving) onClose()}} wide>
    <form className="dialog-form editor-form" inert={saving?'':undefined} onSubmit={async event => {
      event.preventDefault()
      if (saving) return
      setError(''); setSaving(true)
      try {
        let payload = form
        if (advanced) {
          const edited = JSON.parse(raw)
          payload = {...form,groups:edited.groups,claims:edited.claims}
        }
        await onSubmit(payload)
      } catch (error) {
        if (error.name!=='AbortError') setError(error instanceof SyntaxError ? 'JSON 格式有误。' : error.message)
      }
      finally { setSaving(false) }
    }}>
      {firstDraft&&!advanced&&<p className="muted">本次草稿包含下列全部通式和固定结构。点击任一项可查看结构和逐编号分配。保存后按整批输入核算，核算通过后可确认版本。</p>}
      <div className="two-col"><Field label="草稿标题"><input value={form.title} onChange={e=>update({title:e.target.value})} required/></Field>
        <Field label="核算口径"><select value={form.scope} onChange={e=>update({scope:e.target.value})}>
          <option value="finite">完整有限枚举</option><option value="open">开放限定 · 部分核算</option></select></Field></div>
      {stage > 1 && <>
        <div className="form-strip"><span>案例证据 <strong>{form.case_evidence_ids.length}</strong> 条</span>
          <span>本案依据 <strong>{form.support_evidence_ids.length}</strong> 条</span>
          <button type="button" className="button secondary small" disabled={!selectedRefs.length} onClick={() => update({
            case_evidence_ids:[...new Set([...form.case_evidence_ids,...selectedCase.map(item=>item.id)])],
            support_evidence_ids:[...new Set([...form.support_evidence_ids,...selectedSupport.map(item=>item.id)])],
          })}>加入材料页选中的证据</button></div>
        <div className="chips">
          {['case_evidence_ids','support_evidence_ids'].flatMap(key => form[key].map(id => {
            const ref = knownRefs.get(id)
            return <button className="chip" type="button" key={id} onClick={()=>update({[key]:form[key].filter(item=>item!==id)})}
              aria-label={'移除证据 '+(ref?.label||shortId(id))}>{ref?.title||'历史证据'} · {ref?.label||shortId(id)} ×</button>
          }))}
        </div>
        {!form.case_evidence_ids.length && <p className="muted">请在分层页勾选参考案例。</p>}
        <Field label="修改理由与本案支持"><textarea value={form.reason} onChange={e=>update({reason:e.target.value})} required rows={2}/></Field>
      </>}
      {stage === 3 && <fieldset className="checks"><legend>本次指定的现有技术</legend>
        {data.documents.filter(item=>item.kind==='prior'&&item.status==='ready').map(item=><label key={item.id}>
          <input type="checkbox" checked={form.prior_document_ids.includes(item.id)} onChange={e=>update({
            prior_document_ids:e.target.checked?[...form.prior_document_ids,item.id]:form.prior_document_ids.filter(id=>id!==item.id),
          })}/>{item.title}</label>)}
        {!data.documents.some(item=>item.kind==='prior'&&item.status==='ready') && <span className="muted">请在现有技术对照页上传并解析对比 PDF。</span>}
      </fieldset>}
      <div className="form-strip">
        <strong>通式与组合</strong><button type="button" className="button secondary small" onClick={()=>{
          if (advanced) {
            try {const value=JSON.parse(raw); update(value); setAdvanced(false); setActive(0); setError('')}
            catch {setError('请先修正 JSON。')}
          } else { setRaw(JSON.stringify({groups:form.groups,claims:form.claims},null,2)); setAdvanced(true) }
        }}><Code2 size={15}/>{advanced?'表单视图':'高级规则编辑'}</button></div>
      {stage===1&&variableGroups.length>0&&<label className="check-inline">
        <input type="checkbox" checked={Boolean(form.write_combination_limits)}
          onChange={event=>update({write_combination_limits:event.target.checked})}/>
        <span>将允许组合作为关联限定写入正文</span>
      </label>}
      {stage===1&&form.write_combination_limits&&
        <small className="muted">使用下方「允许组合」设置。默认采用已观察到的整组取值。</small>}
      {advanced ? <textarea className="code-area" aria-label="规则 JSON" rows={13} value={raw} onChange={e=>setRaw(e.target.value)}/> : <>
        {stage===1&&<section className="draft-groups" aria-label="草稿包含的结构">
          <h3>{variableGroups.some(({item})=>atomSiteCount(item))?'带变量的通式':'带 R 位的通式'} · {variableGroups.length} 套</h3>
          <div className="chips">{variableGroups.map(entry=>groupButton(entry,
            `${entry.item.name} · ${Object.keys(entry.item.assignments).length} 条分配`))}</div>
          {fixedGroups.length>0 ? <details className="inline-details" open={fixedGroups.some(({index})=>index===active) || undefined}>
            <summary>固定结构 · {fixedGroups.length} 个</summary>
            <div className="chips fixed-group-list">{fixedGroups.map(entry=>{
              const ids = Object.keys(entry.item.assignments)
              return groupButton(entry,ids.length===1 ? `分子 ${ids[0]}` : entry.item.name)
            })}</div>
          </details> : <p className="muted">固定结构 · 0 个</p>}
        </section>}
        <div className="chips">
          {(stage===1?incompleteGroups:groupEntries).map(entry=>groupButton(entry,entry.item.name))}
          <button type="button" className="chip" onClick={()=>{
            update({groups:[...form.groups,{name:'通式 '+(form.groups.length+1),core:'',assignments:{},combinations:null}]})
            setActive(form.groups.length);setAssignment('')
          }}><Plus size={14}/>新增通式</button>
        </div>
        {group && <div className="group-form">
          {stage===1&&group.core&&<Mol smiles={group.core} xSites={xSites} compact monochrome alt={group.name+'的结构'}
            atoms={anchor?.core===group.core?[anchor.index]:null}/>}
          <div className="two-col"><Field label="通式名称"><input value={group.name} onChange={e=>changeGroup({name:e.target.value})} required/></Field>
            <Field label={coreLabel}><div className="input-action"><input aria-label={coreLabel} className="mono" value={group.core} onChange={e=>changeGroup({core:e.target.value})} required placeholder="[*:1]c1ccccc1"/>
              {!xSites&&<button type="button" className="button secondary small" onClick={()=>openEditor(group.core, core=>changeGroup({core}), {formulaInput:stage===1})}><Pencil size={14}/>绘制</button>}</div></Field></div>
          {xSites>0&&<p className="muted">{group.atom_choices
            ? '各 X 位按已定义的元素选项填写：'+Object.entries(group.atom_choices).map(([site,values])=>site+'='+values.join('/')).join('，')+'。'
            : '骨架中的 [cH:1] 对应 X1'+(xSites===2?'，[cH:2] 对应 X2':'')+'。每组填写各 X 位的 CH 或 N 取值。'}各 R 位片段用 | 分隔。</p>}
          {linked?.error&&<small className="field-error">{linked.error}</small>}
          {sites&&<LinkedRGuide sites={sites} options={linkedROptions(group)} listId={linkedListId}
            onHighlight={index=>setAnchor({core:group.core,index})}/>}
          {focusMoleculeId&&focusedRecord&&focusedFragments&&<section className="focused-molecule-repair" aria-label={'修正分子 '+focusMoleculeId}>
            <strong>当前修正对象 · 分子 {focusMoleculeId} · {group.name}</strong>
            <Mol smiles={focusedRecord.raw||focusedRecord.key} compact monochrome alt={'分子 '+focusMoleculeId+' 原始结构'}/>
            <p>原始 SMILES <code>{focusedRecord.raw||focusedRecord.key}</code></p>
            <p>现有取值</p><div className="chips">{focusedFragments.map((fragment,index)=><code className="chip" key={index}>{fragment}</code>)}</div>
          </section>}
          <details className="inline-details" open={Boolean(sites||(focusMoleculeId&&Object.hasOwn(group.assignments,focusMoleculeId)))||undefined}><summary>逐编号分配 · {Object.keys(group.assignments).length} 条</summary>
            <div className="assignment-list">
              {Object.entries(group.assignments).map(([id,combo])=><div key={sites?id:JSON.stringify([id,combo])}
                ref={id===focusMoleculeId?focusedAssignmentRef:null}
                className={'assignment'+(sites?' linked-assignment':'')+(id===focusMoleculeId?' focused-assignment':'')}>
                <Badge>{id}</Badge>{id===focusMoleculeId&&<Badge tone="good">当前修正</Badge>}{sites ? <LinkedRCombo combo={combo} sites={sites} listId={linkedListId} label={'分子 '+id}
                  onChange={value=>changeGroup({assignments:{...group.assignments,[id]:value}})}/> :
                  <input aria-label={'分子 '+id+' 的取代基'} defaultValue={combo.join(' | ')} onBlur={e=>changeGroup({assignments:{...group.assignments,[id]:parts(e.target.value)}})}/>}
                <button type="button" className="icon-button" aria-label={'删除分配 '+id} onClick={()=>{
                  const values={...group.assignments}; delete values[id]; changeGroup({assignments:values})
                }}><Trash2 size={16}/></button></div>)}
              <div className="assignment"><select aria-label="新增分子编号" value={assignment} onChange={e=>setAssignment(e.target.value)}>
                <option value="">选编号</option>{allNumbers.filter(id=>!(id in group.assignments)).map(id=><option key={id}>{id}</option>)}</select>
                <button type="button" className="button secondary small" disabled={!assignment} onClick={()=>{
                  changeGroup({assignments:{...group.assignments,[assignment]:[]}});setAssignment('')
                }}>添加分配</button></div>
            </div>
          </details>
          <Field label="允许组合"><select value={group.combinations===null?'observed':'custom'} onChange={e=>changeGroup({
            combinations:e.target.value==='observed'?null:uniqueCombos(group),
          })}><option value="observed">保留逐编号出现的组合</option><option value="custom">编辑允许组合</option></select></Field>
          {group.combinations!==null&&<div className="assignment-list">
            {group.combinations.map((combo,index)=><div className={'assignment'+(sites?' linked-assignment':'')} key={index}><Badge>{index+1}</Badge>
              {sites ? <LinkedRCombo combo={combo} sites={sites} listId={linkedListId} label={'允许组合 '+(index+1)} onChange={value=>{
                const values=[...group.combinations];values[index]=value;changeGroup({combinations:values})
              }}/> : <input aria-label={'允许组合 '+(index+1)} value={combo.join(' | ')} onChange={e=>{
                const values=[...group.combinations];values[index]=e.target.value.split('|').map(item=>item.trimStart());changeGroup({combinations:values})
              }} onBlur={e=>{const values=[...group.combinations];values[index]=parts(e.target.value);changeGroup({combinations:values})}}/>}
              <button type="button" className="icon-button" aria-label={'移除组合 '+(index+1)} onClick={()=>changeGroup({combinations:group.combinations.filter((_,i)=>i!==index)})}><Trash2 size={16}/></button>
            </div>)}
            <div className="input-action">{!sites&&<input aria-label="新组合片段" value={newCombo} onChange={e=>setNewCombo(e.target.value)} placeholder="例如：Cl[*:1] | CC[*:2]"/>}
              <button type="button" className="button secondary small" onClick={()=>{changeGroup({combinations:[...group.combinations,sites?[]:parts(newCombo)]});setNewCombo('')}}>添加组合</button></div>
          </div>}
          {form.groups.length>1&&<button type="button" className="text-button danger" onClick={()=>{
            update({groups:form.groups.filter((_,i)=>i!==active)});setActive(0)
          }}>移除此通式</button>}
        </div>}
        {stage===1&&comparableCandidates.length>0&&<details className="inline-details">
          <summary>比较候选通式</summary>
          {comparableCandidates.map(item=><section key={item.id}>
            <p>{item.input_ids.length} 个分子 · {item.input_ids.join('、')}</p>
            {item.assessment&&<p className="muted">按本组原始输入和默认成文范围核算。先看完整性、归属和范围，再比较环和常见官能团的切分、变量与片段数。采用后仍会整批重算。</p>}
            {[item,...item.alternatives].sort((a,b)=>(a.assessment?.rank??Infinity)-(b.assessment?.rank??Infinity)).map(option=>{
              const core=option.groups[0].core
              const assessment=option.assessment
              const assigned=form.groups.some(group=>group.core===core&&
                Object.keys(group.assignments).length===item.input_ids.length&&item.input_ids.every(id=>Object.hasOwn(group.assignments,id)))
              return <div className="list-row" key={option.id}>
                <div><strong>{option.id}</strong>
                  {assessment&&<div className="muted">{assessment.status==='unavailable'?'候选核算未完成':<>
                    回拼 {assessment.verified}/{assessment.total} · {{
                      verified:'成文核算一致',expanded:'成文有额外结构',partial:'范围核算未完成',needs_correction:'存在待核对项'
                    }[assessment.status]}
                    <br/>{assessment.variables} 个变量 · {assessment.fragments} 种具体取值 · {assessment.mapping_issues} 条归属问题
                    {assessment.boundary_checked!=null&&<><br/>已定位切口 {assessment.boundary_checked}/{assessment.total}
                      {assessment.boundary_checked>0&&` · 切开环键 ${assessment.ring_cuts} 条分子 · 切开常见官能团 ${assessment.functional_cuts} 条分子`}
                    </>}
                  </>}</div>}
                  <Mol smiles={core} compact monochrome alt={`候选 ${option.id}`}/></div>
                <button type="button" className="button secondary small" disabled={assigned} aria-label={'使用候选 '+option.id}
                  onClick={()=>{
                    setCandidateMessage('')
                    try {
                      const preserved=applySelection(item.input_ids,option.groups)
                      setCandidateMessage(preserved?'已采用候选，原自定义组合仍需复核。':'已采用候选，保存后重新核算整批。')
                    } catch (error) {setError(error.message)}
                  }}>{assigned?'当前使用':'采用'}</button>
              </div>
            })}
          </section>)}
          {candidateMessage&&<div role="status" className="alert good">{candidateMessage}</div>}
        </details>}
        {stage===1&&<ScopedDecomposition {...{root,batchId,openEditor,refresh,records}} onApply={applySelection}/>}
        {stage>1 && <div className="claim-edit"><div className="form-strip"><strong>权利要求层级</strong>
          <button type="button" className="button secondary small" onClick={()=>{
            let index = form.claims.length + 1
            while(form.claims.some(claim=>claim.id==='C'+index)) index++
            update({claims:[...form.claims,{...defaultClaim(),id:'C'+index,parent:form.claims[0].id}]})
          }}><Plus size={15}/>新增从属项</button></div>
          {form.claims.map((claim,i)=><div className="claim-form" key={i}>
            <div className="form-strip"><Badge>{claim.id}</Badge><span>{claim.parent?'从属 · '+claim.parent:'独立项'}</span>
              {i>0&&<button className="icon-button" type="button" aria-label={'删除 '+claim.id}
                disabled={form.claims.some(item=>item.parent===claim.id)} onClick={()=>update({claims:form.claims.filter((_,j)=>j!==i)})}><Trash2 size={16}/></button>}</div>
            {claim.parent&&<Field label="引用母项"><select value={claim.parent} onChange={e=>changeClaim(i,{parent:e.target.value})}>
              {form.claims.slice(0,i).map(item=><option key={item.id} value={item.id}>{item.id} {item.title}</option>)}
            </select></Field>}
            <Field label="条款标题"><input value={claim.title} onChange={e=>changeClaim(i,{title:e.target.value})} placeholder="可选"/></Field>
            {claim.parent&&<fieldset className="checks"><legend>限定适用通式</legend>{form.groups.map(g=><label key={g.name}><input type="checkbox"
              checked={claim.groups===null||claim.groups.includes(g.name)} onChange={e=>{
                const current=claim.groups??form.groups.map(g=>g.name)
                const combinations={...claim.combinations}
                if(!e.target.checked) delete combinations[g.name]
                changeClaim(i,{groups:e.target.checked?[...current,g.name]:current.filter(item=>item!==g.name),combinations})
              }}/>{g.name}</label>)}</fieldset>}
            {claim.parent && <button type="button" className="text-button" onClick={()=>changeClaim(i,{combinations:
              Object.fromEntries(form.groups.filter(g=>claim.groups===null||claim.groups.includes(g.name))
                .map(g=>[g.name,Object.values(g.assignments)]))})}>从属项限于已观察组合</button>}
            {Object.keys(claim.combinations||{}).length>0&&<small>从属项使用独立的有限组合，详情见高级规则编辑。</small>}
            {form.scope==='open'&&<Field label="人工文字限定"><textarea value={claim.text} onChange={e=>changeClaim(i,{text:e.target.value})} rows={2}/></Field>}
          </div>)}
        </div>}
      </>}
      {error&&<div className="alert error" role="alert">{error}</div>}
      <div className="modal-footer"><button type="button" className="button secondary" onClick={onClose}>取消</button>
        <button className="button primary" disabled={saving}>{saving?'保存中…':firstDraft?'保存基础草稿并核算':'保存新版本并重算'}</button></div>
    </form>
  </Modal>
}

function useTotalResponse(path, job) {
  const [response, setResponse] = useState(null)
  useEffect(()=>{
    if(!path||job?.status!=='done') return
    let active=true
    api(path).then(result=>{
      if(active) setResponse({id:job.id,result})
    }).catch(error=>{
      if(active) setResponse({id:job.id,error:error.message})
    })
    return()=>{active=false}
  },[path,job?.id,job?.status])
  return response?.id===job?.id ? response : null
}

export default function StructureWorkspace({ project,onScopeRefresh,data,version,versionSwitching=false,selectedRefs,reviewable,run,refresh,openEditor,onLatest,onSaved,onLayering,onPrior,onRestore }) {
  const root='/projects/'+project
  const drawingEntryId=useId()
  const navigationRef=useRef(null)
  const differencesRef=useRef(null)
  const {saveChange,confirmation}=useStage1Save(root)
  const batch=data.batch
  const [selected,setSelected]=useState(null)
  const [traceTarget,setTraceTarget]=useState(null)
  const moleculeCard=useRef(null)
  const [selectedDraftGroup,setSelectedDraftGroup]=useState(null)
  const pendingDraftGroupRef=useRef(null)
  const [candidate,setCandidate]=useState('')
  const coreInput=useRef(null)
  const [candidateResult,setCandidateResult]=useState(null)
  const [choices,setChoices]=useState({})
  const [candidateError,setCandidateError]=useState('')
  const [dialog,setDialog]=useState(null)
  const [batchTask,setBatchTask]=useState(null)
  const batchAction=Boolean(batchTask)
  const [schemeMessage,setSchemeMessage]=useState('')
  const switchingScheme=Boolean(schemeMessage)
  const drawingRef=useRef(null)
  const [expandedSchemes,setExpandedSchemes]=useState(true)
  const [schemePreview,setSchemePreview]=useState(null)
  const [schemeOriginal,setSchemeOriginal]=useState(null)
  const [historicalBatch,setHistoricalBatch]=useState(null)
  const [highlight,setHighlight]=useState(null)
  const [schemeChoice,setSchemeChoice]=useState(null)
  const old=version&&version.revision.id!==data.project.head_id
  const latestDeferred=!onLayering&&data.versions.find(item=>item.id===data.project.head_id)?.stage>1
  const waitingForVersion=Boolean(data.project.head_id&&!version)
  const outcome=version?.job.result
  const programTotalJob=version&&(data.jobs.find(item=>item.kind==='total_formula'&&item.target===version.revision.id)
    ||version.total_formula_job)
  const revisionId=version?.revision.id
  const resultDigest=version?.stage1_assessment?.current?.result_digest
  const staleReview=dialog?.review && (dialog.baseId!==revisionId || dialog.resultDigest!==resultDigest || old || versionSwitching)
  const totalFormulaPath=revisionId ? root+'/revisions/'+revisionId+'/total-formula' : null
  const assistedJob=version&&(data.jobs.find(item=>item.kind==='total_formula_assisted'&&item.target===revisionId)
    ||version.assisted_total_formula_job)
  const programResponse=useTotalResponse(totalFormulaPath, programTotalJob)
  const assistedResponse=useTotalResponse(totalFormulaPath ? totalFormulaPath+'?assisted=true' : null, assistedJob)
  const ranges = new Map((outcome?.claim_ranges||[]).map(row=>[row.claim_id,row]))
  const job=data.jobs.find(item=>item.target===batch?.id && ['scaffolds','decompose'].includes(item.kind))
  const currentCandidates = candidateResult?.jobId===job?.id ? candidateResult : null
  const proposal = currentCandidates?.candidates ?? []
  const buildingCandidates=job?.status==='queued'||job?.status==='running'
  const historicalId=old&&version.revision.batch_id!==batch?.id?version.revision.batch_id:null
  const historical=historicalBatch?.id===historicalId?historicalBatch:null
  const source=historicalId?historical?.batch:batch
  useEffect(()=>{
    setSelected(null)
  },[historicalId,batch?.id])
  useEffect(()=>{
    setHighlight(null)
    setTraceTarget(null)
    setSchemeOriginal(null)
  },[batch?.id,revisionId])
  useEffect(()=>{
    if (!traceTarget || !moleculeCard.current) return
    const card=moleculeCard.current
    card.querySelector('[data-return-to-source]')?.focus({preventScroll:true})
    card.querySelector('.mol')?.scrollIntoView({block:'center'})
  },[traceTarget])
  useEffect(()=>{
    if (!version?.revision.id) return
    setSelectedDraftGroup(pendingDraftGroupRef.current)
    pendingDraftGroupRef.current=null
  },[version?.revision.id])
  useEffect(()=>{
    if (!historicalId) return
    let active=true
    api(root+'/batches/'+historicalId)
      .then(value=>{
        if (value.id!==historicalId) throw new Error('返回的批次与历史版本不匹配。')
        if (active) setHistoricalBatch({id:historicalId,batch:value})
      })
      .catch(error=>{if (active) setHistoricalBatch({id:historicalId,error:error.message})})
    return ()=>{active=false}
  },[root,historicalId])
  useEffect(()=>{
    if(job?.status!=='done') {
      if(buildingCandidates) {setChoices({});setCandidateError('')}
      return
    }
    let alive=true
    api(root+'/jobs/'+job.id).then(({result})=>{
      if(!alive) return
      const candidates = result.candidates ?? [
        {id:'D1',core:null,groups:result.groups,pending:result.pending,input_ids:[]},
      ]
      setChoices({});setCandidateResult({jobId:job.id,candidates});setCandidateError('')
    }).catch(error=>{if(alive)setCandidateError(error.message)})
    return()=>{alive=false}
  },[root,job?.id,job?.status,buildingCandidates])
  if (versionSwitching) return null
  if(!batch&&!version) return <section className="panel"><Empty title="导入分子开始分析" Icon={FlaskConical}>
    <p>支持 Excel（.xlsx）和 UTF-8 CSV，第一行直接写表头，包含编号（编号 / 分子编号 / ID / No.）和 SMILES 两列。</p>
    <div className="import-guide">
      <div className="import-guide-head">
        <strong>文件格式示例（Excel / CSV）</strong>
        <a className="button secondary small" href="/api/templates/molecules.xlsx" download="markush-molecules-template.xlsx">
          <Download size={15}/>下载 Excel 模板（.xlsx）
        </a>
      </div>
      <table className="import-sample-table" aria-label="分子导入表格格式示例">
        <thead><tr><th>编号</th><th>SMILES</th></tr></thead>
        <tbody>
          <tr><td>001</td><td><code>Cc1ccnc(F)c1</code></td></tr>
          <tr><td>002</td><td><code>CCc1ccnc(F)c1</code></td></tr>
          <tr><td>003</td><td><code>Cc1ccnc(Cl)c1</code></td></tr>
        </tbody>
      </table>
      <ul className="import-tips">
        <li>第一行直接放表头，不要在表头上方加合并大标题或说明行。</li>
        <li>编号和 SMILES 请填写纯文本值，勿使用 Excel 公式或直接粘贴 ChemDraw 结构图。</li>
        <li>模板已将「编号」列设为文本格式（防止 001 变 1 或 1-2 变日期）；多工作表文件请只保留一张要导入的表。</li>
      </ul>
    </div>
  </Empty></section>
  const chosen = item => item.alternatives?.find(option=>option.id===choices[item.id]) ?? item
  const proposals=proposal.flatMap(item=>chosen(item).groups)
  const savedGroups=version?.revision.data.groups??proposals
  const savedDraft=version?.stage1_draft
  const alreadyUnique=Boolean(savedDraft&&outcome?.exact&&savedGroups.length===1&&hasVariables(savedGroups[0]))
  const schemes=version?.revision.stage===1 ? version?.stage1_schemes : null
  const activeScheme=schemes?.active || (alreadyUnique ? 'unique' : 'grouped')
  const hasUniqueTrack=Boolean(schemes?.unique)
  const hasGroupedTrack=Boolean(schemes?.grouped)
  const groupedReference=old ? version?.grouped_stage1_reference : null
  const chosenScheme=schemeChoice?.revision===revisionId ? schemeChoice?.mode : null
  const viewingGroupedReference=Boolean(old&&groupedReference&&chosenScheme==='grouped')
  const assistedReady=Boolean(assistedResponse?.result?.status==='verified'&&assistedResponse?.result?.draft)
  const showingAssisted=Boolean(old&&assistedReady&&chosenScheme==='assisted')
  const totalFormulaJob=showingAssisted ? assistedJob : programTotalJob
  const response=showingAssisted ? assistedResponse : programResponse
  const total = response?.result
  const assistedQuery=showingAssisted ? '?assisted=true' : ''
  const programTotal=programResponse?.result
  const needsModelFormula=programTotalJob?.status==='failed'||
    (programTotalJob?.status==='done'&&Boolean(programTotal?.model_reason))
  const canRequestModel=Boolean(data.stage1_model_available&&!old&&version?.revision.stage===1&&
    !hasUniqueTrack&&outcome?.exact&&outcome.generated_count>1&&needsModelFormula)
  const showAssistedPanel=!groupedReference&&(canRequestModel||Boolean(assistedJob&&(!hasUniqueTrack||!old)))
  const compareFormulas=Boolean((hasUniqueTrack&&hasGroupedTrack)||groupedReference||savedDraft&&
    (savedGroups.length>1||(alreadyUnique&&total?.draft&&!total.equivalent)))
  const previewingTotal=Boolean(old&&!groupedReference&&compareFormulas&&outcome?.exact&&total?.draft&&
    (showingAssisted||chosenScheme==='total'))
  const viewingUnique=old
    ? (previewingTotal||Boolean(groupedReference&&!viewingGroupedReference))
    : (activeScheme==='unique')
  const schemeLabel=viewingUnique||(alreadyUnique&&!compareFormulas)?'唯一通式':compareFormulas?'分组通式':undefined
  const previewVersion=viewingGroupedReference ? groupedReference : version
  const chainAiJob=!old&&!previewingTotal&&!viewingGroupedReference&&data.jobs.find(
    item=>item.kind==='linked_chain_ai'&&item.target===previewVersion?.revision.id)
  const chainAiPending=['queued','running'].includes(chainAiJob?.status)
  const groups=previewingTotal?[total.group]:previewVersion?.revision.data.groups??savedGroups
  const draft=previewingTotal?total.draft:previewVersion?.stage1_draft
  const variableCount=groups.filter(hasVariables).length
  const hasAtomVariables=groups.some(group=>atomSiteCount(group))
  const fixedCount=groups.length-variableCount
  const draftGroup=draft&&groups.find(item=>item.name===selectedDraftGroup)
  const sourceChoices=moleculeChoices(source?.records||[])
  const row=draftGroup ? source?.records.find(item=>Object.hasOwn(draftGroup.assignments,item.id))
    : sourceChoices.find(item=>item.value===selected)?.record||source?.records[0]
  const traceRevision=previewVersion?.revision.id
  const activeTarget=traceTarget && traceTarget.line===row?.line && traceTarget.revisionId===traceRevision ? traceTarget : null
  const activeHighlight=highlight && highlight.line===row?.line && highlight.revisionId===traceRevision ? highlight : null
  const stage1Structure=!version||version.revision.stage===1
  // A trace points into the original SMILES. Candidate alignments instead index
  // the canonical SMILES, whose atom order may be completely different.
  const candidateAlignment=activeHighlight?.order==='key'
  const moleculeSmiles=stage1Structure && row?.key && !candidateAlignment ? row.raw||row.key : row?.key
  const group=draftGroup||groups.find(item=>row&&Object.hasOwn(item.assignments,row.id))
  const groupRef=group&&draft?.structures[group.name]
  const editSavedFigures=Boolean(!old&&!viewingGroupedReference&&savedDraft&&version.job.status==='done')
  const editTotalFigures=Boolean(editSavedFigures&&total?.draft&&version.can_save_total_formula)
  const editVisibleFigures=previewingTotal ? editTotalFigures : editSavedFigures
  const editLinkedRules=editSavedFigures&&!previewingTotal&&!chainAiPending
  const groupCombos=stage1Structure&&group&&hasVariables(group) ? uniqueCombos(group) : null
  const fixedStructure=stage1Structure&&group&&!hasVariables(group)
  const partialScope=outcome?.scope==='open'
  const retainedStereo=(source?.records||[]).filter(r=>r.warnings?.includes('unspecified_stereo'))
  const report=outcome?.validation
  const findings=outcome?[...outcome.pending,...outcome.issues,...outcome.claim_issues,...(report?.issues||[]),...outcome.unassigned_ids.map(id=>({id,reason:'未分配通式'}))]:
    [...(source?.records||[]).flatMap(item=>item.problems.map(reason=>({id:item.id,line:item.line,reason}))),...proposal.flatMap(item=>chosen(item).pending)]
  const choiceByLine=new Map()
  const choiceById=new Map()
  for (const choice of sourceChoices) {
    choiceByLine.set(choice.record.line, choice)
    if (choice.record.id!=null) {
      choiceById.set(choice.record.id, choiceById.has(choice.record.id) ? null : choice)
    }
  }
  function findingKey(item) {
    if (item.line!=null) {
      const choice=choiceByLine.get(item.line)
      return choice && (item.id==null || choice.record.id===item.id) ? choice.value : null
    }
    if (item.id==null) return null
    const choice=choiceById.get(item.id)
    return choice ? choice.value : null
  }
  const validationIssues=stage1Structure ? report?.issues||[] : []
  const validationRows=stage1Structure ? (report?.abnormal_rows||report?.rows||[]) : []
  const issuesByKey=new Map()
  for (const issue of validationIssues) {
    const key=findingKey(issue)
    if (key==null) continue
    const list=issuesByKey.get(key)
    if (list) list.push(issue)
    else issuesByKey.set(key,[issue])
  }
  const assignmentsByKey=new Map()
  for (const row of validationRows) {
    const key=findingKey(row)
    if (key==null) continue
    const entries=(row.assignments||[]).map(assignment=>({...assignment,id:row.id,line:row.line}))
    if (!entries.length) continue
    const list=assignmentsByKey.get(key)
    if (list) list.push(...entries)
    else assignmentsByKey.set(key,entries)
  }
  const findingsByMolecule=new Map()
  const mergeUnique=(previous,next,identity)=>[...new Map([...(previous||[]),...next].map(value=>[identity(value),value])).values()]
  if (stage1Structure) for (const item of findings) {
    if (!item.id && item.line==null) continue
    const key=findingKey(item)
    if (key==null) continue
    const rowIssues=(issuesByKey.get(key)||[]).filter(issue=>!item.group||!issue.group||item.group===issue.group)
    const rowAssignments=(assignmentsByKey.get(key)||[]).filter(assignment=>!item.group||assignment.group===item.group)
    const previous=findingsByMolecule.get(key)
    findingsByMolecule.set(key,{
      ...(previous||item),
      reasons:[...new Set([...(previous?.reasons||[]),item.reason].filter(Boolean))],
      validationIssues:mergeUnique(previous?.validationIssues,rowIssues,value=>
        JSON.stringify([value.group,value.code,value.sites||[],value.reason])),
      validationAssignments:mergeUnique(previous?.validationAssignments,rowAssignments,value=>
        JSON.stringify([value.group,value.status,value.reason])),
    })
  }
  const displayedFindings=stage1Structure?[...findingsByMolecule.values()]:findings
  const missing=(outcome?.missing_ids||[]).filter(id=>{
    const key=findingKey({id})
    return key!=null&&!findingsByMolecule.has(key)
  })
  const unlocatedReasons=stage1Structure?findings.filter(item=>(item.id||item.line!=null)&&findingKey(item)==null)
    .map(item=>`${item.id?`编号 ${item.id}`:`输入第 ${item.line} 行`}：${item.reason||'待核对'}（无法唯一关联到输入行）`):[]
  const otherReasons=stage1Structure?[...new Set([
    ...findings.filter(item=>!item.id&&item.line==null).map(item=>item.reason),...unlocatedReasons,
  ].filter(Boolean))]:[]
  const issueCount=displayedFindings.length+missing.length
  const stage1ReviewBlock=version?.revision.stage===1 && (report?.status!=='verified' ||
    (outcome?.alignment && (outcome.alignment.status!=='consistent' ||
      Boolean(outcome.alignment.review_ids?.length || outcome.alignment.unassessed_ids?.length))))
  const canRecheckListed=stage1ReviewBlock&&partialScope&&version.job.status==='done'
  const stage1CoverageBusy=stage1Structure&&['queued','running'].includes(version?.job.status)
  const processingJob=!old&&(buildingCandidates?job:stage1CoverageBusy?
    data.jobs.find(item=>item.id===version.job.id)||version.job:!version&&job?.status==='failed'?job:null)
  const inDrawingView=stage1Structure&&!previewingTotal&&!viewingGroupedReference
  const canDraw=inDrawingView&&!old&&!waitingForVersion&&!version?.revision.reviewed_at&&batch&&
    (!version||version.revision.batch_id===batch.id)
  const savedOutcome=inDrawingView&&!versionSwitching&&version&&version.revision.batch_id===source?.id&&
    version.job.target===revisionId&&outcome
  const drawingSummary=savedOutcome?.drawing_summary
  const scope=savedOutcome?.draft_scope
  const scopeNotice=scopeWarnings(scope)
  const followUp=canDraw&&drawingFollowUp(drawingSummary,savedGroups)
  const hasFindings=!!(findings.length||outcome?.missing_ids.length||outcome?.extras.length)
  const showDifferences=!viewingGroupedReference&&(!stage1Structure||hasFindings||!!version?.delta||!!followUp||!!scopeNotice)
  const showCandidateTools=!stage1Structure||(!version&&!waitingForVersion&&!buildingCandidates)
  function selectMolecule(id,line) {
    setTraceTarget(null)
    setHighlight(null)
    setSelected(line==null ? id : sourceChoices.find(choice=>choice.record.line===line)?.value)
    setSelectedDraftGroup(null)
  }
  function locateAssignment(id,line,alignment,originLabel='原处') {
    const choice=line==null ? choiceById.get(id) : choiceByLine.get(line)
    if (!choice || (id!=null && choice.record.id!==id)) return
    const target={line:choice.record.line,revisionId:traceRevision}
    selectMolecule(choice.value)
    if (alignment?.length) setHighlight({...target,order:'key',atoms:alignment})
    setTraceTarget({...target,originLabel,origin:document.activeElement,scrollY:window.scrollY})
  }
  function returnToSource() {
    const {origin,scrollY}=traceTarget
    setTraceTarget(null)
    if (origin?.isConnected && origin.getClientRects().length) {
      origin.focus({preventScroll:true})
      origin.scrollIntoView({block:'center'})
    } else window.scrollTo({top:scrollY})
  }
  function selectDraftGroup(name) {
    setSelectedDraftGroup(name); setHighlight(null); setTraceTarget(null)
  }
  function choosePreview(mode, groupName = null) {
    setSchemeChoice({revision:revisionId,mode})
    selectDraftGroup(groupName)
  }
  async function previewStage1Scheme(mode, groupName = null) {
    const targetScheme = mode === 'grouped' ? 'grouped' : 'unique'
    const isAssisted = mode === 'assisted'
    if (old || !version || version.revision.stage !== 1) {
      choosePreview(mode, groupName)
      return
    }
    if (targetScheme === activeScheme && !isAssisted) {
      if (groupName !== undefined) selectDraftGroup(groupName)
      return
    }
    if (switchingScheme || versionSwitching) return
    const target = !isAssisted && schemes?.[targetScheme]
    const response = isAssisted ? assistedResponse : programResponse
    setSchemeMessage('正在读取方案草稿…')
    try {
      await run(async()=>{
        const saved = target ? await api(root+'/revisions/'+target.revision_id+'?preview_only=true') : null
        const candidate = saved ? null : response?.result
        const draft = saved?.stage1_draft || candidate?.draft
        if (!draft) throw new Error('该方案尚未生成草稿，请刷新后再查看。')
        const reason = saved
          ? (saved.job.status!=='done' ? '目标草稿尚未完成核算。' : '')
          : !version.can_save_total_formula ? '当前稿含自定义限定，请先核对适用范围。'
          : candidate.needs_update ? '请按当前规则重新试算连接位置。'
          : candidate.model_reason==='position_review'||candidate.alignment?.status!=='consistent'||
              Boolean(candidate.alignment?.review_ids?.length||candidate.alignment?.unassessed_ids?.length)
            ? '连接位置尚未核对通过。'
          : !draft.text_audit?.ok ? '正文仍有待核对项。' : ''
        setSchemePreview({saved,candidate,draft,reason,groupName,
          title:targetScheme==='grouped'?'分组通式':isAssisted?'模型唯一通式':'唯一通式',
          body:{scheme:targetScheme, assisted:isAssisted, recreate:isAssisted, expected_head:revisionId,
            ...(saved ? {expected_target:saved.revision.id} : {expected_job:response.id})}})
      })
    } finally { setSchemeMessage('') }
  }
  async function previewDesign(identifier) {
    const job=identifier.startsWith('model-') ? assistedResponse?.id : programResponse?.id
    if (old||!job||switchingScheme||versionSwitching) return
    const path=totalFormulaPath+'/designs/'+encodeURIComponent(identifier)
    setSchemeMessage('正在复核候选的变量与成文范围…')
    try {
      await run(async()=>{
        const candidate=await api(path+'?job_id='+encodeURIComponent(job))
        setSchemePreview({candidate,draft:candidate.draft,title:candidate.title,reason:candidate.blocked,groupName:null,
          body:{expected_head:revisionId},design:{path,body:{job_id:job,preview:candidate.preview}}})
      })
    } finally { setSchemeMessage('') }
  }
  function editDesign(stats) {
    drawingRef.current?.openFormula({name:stats.title,core:stats.cores[0],
      x_sites:stats.x_sites?.[0],atom_choices:stats.atom_choices?.[0]})
  }
  async function adoptScheme() {
    if (!schemePreview || schemePreview.reason || switchingScheme || versionSwitching ||
        old || schemePreview.body.expected_head!==revisionId) return
    const {body,groupName}=schemePreview
    setSchemeMessage('正在采用该方案…')
    try {
      await run(async()=>{
        const design=schemePreview.design
        await api(design?.path||root+'/stage1-scheme/switch',{method:'POST',body:design?.body||body})
        setSchemePreview(null)
        pendingDraftGroupRef.current=groupName
        setSchemeChoice(null)
        selectDraftGroup(groupName)
        onLatest()
        await refresh()
      })
    } finally { setSchemeMessage('') }
  }
  function openDraftFigure(item, fragment = false, fromTotal = false, location = undefined, initialMode = 'replace') {
    const sourceLabel = fromTotal ? '唯一通式' : '基础草稿'
    const query = fromTotal ? '?'+new URLSearchParams({
      total_job:totalFormulaJob.id, ...(showingAssisted?{assisted:'true'}:{}),
    }) : ''
    const hint = fragment
      ? location
        ? '请保留原有连接端点、编号和键型。修改会更新当前通式中引用该取值的组合。'
        : `请保留 ${item.sites.map(site=>`R${site}`).join('、')} 的连接端点（波浪线）和键型。`
      : item.x_sites ? '请保留图中已有的 X 位编号。' : ''
    const cdxml = new URLSearchParams({smiles:item.smiles, x_sites:String(item.x_sites || 0), substituent:String(fragment)})
    const nestedValue = location?.split_id && item.label !== location.template_label
    const canSplitHere = fragment && ((!location?.linked_site && !location?.split_id) || nestedValue) && item.sites?.length === 1
    const fragmentTarget = location && {group:location.group, linked_site:location.linked_site, split_id:location.split_id}
    const connectionNote = location?.connections
      ? `波浪线端从左至右依次连接 ${location.connections.join('、')}。`
      : location?.split_id
        ? item.label === location.template_label
          ? `波浪线端接回 ${location.site_label}，请保留 ${location.variables.join('、')} 的位置标记。`
          : `波浪线端接回 ${location.site_label} 的子位点骨架。`
        : undefined
    const splitConfig = canSplitHere ? {
      site: item.sites[0],
      nested: Boolean(nestedValue),
      treePath:root+'/revisions/'+revisionId+'/fragment-split/tree'+query,
      treeBody:{original:item.smiles,group:location?.group,...(nestedValue?{parent_id:location.split_id}:{})},
      applyTree:async previewId=>onSaved(await applyConfirmedChange(root,revisionId,previewId)),
      onPreviewSplit: (template, displayMode) => api(
        root+'/revisions/'+revisionId+'/fragment-split/preview'+query,
        {method:'POST', body:{original:item.smiles, template, format:'molfile', display_mode:displayMode,
          group:location?.group, ...(nestedValue?{parent_id:location.split_id}:{})}},
      ),
      onApplySplit: async (template, displayMode, checkCanvas) => {
        const result=await saveChange(revisionId,
          root+'/revisions/'+revisionId+'/fragment-split'+query,
          {original:item.smiles, template, format:'molfile', display_mode:displayMode,
            group:location?.group, ...(nestedValue?{parent_id:location.split_id}:{})},checkCanvas,
        )
        await onSaved(result)
      },
    } : null
    const revisionPath = root+'/revisions/'+revisionId
    const savedGroup = !fragment && !fromTotal && version?.revision.data.groups.find(group=>group.name===item.group)
    const canRetry = savedGroup && !item.linked_r && savedGroup.core===item.smiles &&
      (outcome?.unassigned_ids?.length>0 || Object.keys(savedGroup.assignments).some(id=>!outcome?.verified_ids?.includes(id)))
    let preview
    openEditor(item.smiles, async (value,checkCanvas)=>{
      if (value?.lockGroup) {
        checkCanvas?.()
        const result=await api(root+'/batches/'+batch.id+'/drawing/locks',{method:'POST',body:{
          expected_head:revisionId,group:value.lockGroup,pins:value.pins,
        }})
        await onSaved(result,'已锁定选区并另存版本。后续调整将保留选中的原子和连接。')
        return
      }
      const result=fragment
        ? await saveChange(revisionId,revisionPath+'/fragment'+query,
          {original:item.smiles,replacement:value,format:'molfile',...fragmentTarget},checkCanvas)
        : await api(revisionPath+'/core/apply'+query,{method:'POST',body:value})
      const notes = !fragment && preview?.preview_id===value.preview_id && migrationNotes(preview[value.choice])
      await onSaved(result, notes?.length ? '已保存新版本。'+notes.join('') : undefined)
    }, {
      lockGroup:savedGroup && savedGroup.core===item.smiles && !old && !version.revision.reviewed_at &&
        version.revision.stage===1 ? savedGroup.name : null,
      lockChoices:savedGroup?.atom_choices,
      retrySavedCore:canRetry ? ()=>api(revisionPath+'/core/preview',
        {method:'POST',body:{group:item.group,replacement:item.smiles,retry_saved:true}}) : null,
      previewCore:fragment ? null : async (replacement,position_strategy)=>{
        preview = await api(revisionPath+'/core/preview'+query,
          {method:'POST',body:{group:item.group,replacement,format:'molfile',position_strategy}})
        return preview
      },
      title:`编辑结构 · ${item.label}`,
      hint:hint+(fragment
        ? canSplitHere
          ? `仅修改当前这一个片段。若想把大基团拆成多个子 R 位并批量归类同组片段，请切换到上方「拆分为子 R 位」。保存时会从${sourceLabel}生成新版本。`
          : `保存时会从${sourceLabel}生成新版本。`
        : `可以新增、相连或删除 R 位（删除 R 位时会自动清理旧分配并重算）。若只是想把某个大取代基写成 R1a/R1b 子位点层级，无需改通式，直接点击正文里的片段图选「拆分为子 R 位」即可。保存时会从${sourceLabel}生成新版本。`),
      cdxmlUrl:'/api/structure/cdxml?'+cdxml,
      submitLabel:'保存并重新核算', direct:true, formulaXSites:fragment?null:item.x_sites || 0,
      fragmentSites:fragment?(item.end_order || item.sites):null,
      fragmentConnectionNote:connectionNote,
      splitConfig,
      initialMode,
    })
  }
  async function toggleCombinationLimits(enable,previewId) {
    if (!version || old || batchAction || stage1CoverageBusy || versionSwitching) {
      throw new Error('当前稿正在更新，请核对版本后重新试算。')
    }
    setBatchTask({kind:'limits'})
    try {
      const result=await applyConfirmedChange(root,revisionId,previewId)
      await onSaved(result,enable ? '已写入关联限定并重新核算。' : '已取消关联限定并重新核算。')
    } finally { setBatchTask(null) }
  }
  async function removeFragmentSplit(split) {
    const result=await saveChange(revisionId,root+'/revisions/'+revisionId+'/fragment-split/remove',
      {split_id:split.id,group:split.group})
    await onSaved(result,'已撤销该子 R 位拆分并生成新版本。')
  }
  function openGroupFigure(item, label, fromTotal) {
    openDraftFigure({label, group:item.name, smiles:item.core, x_sites:atomSiteCount(item)}, false, fromTotal)
  }
  function fillCore(core) {
    setCandidate(core)
    const input=coreInput.current
    input.form.scrollIntoView({block:'center'})
    input.focus({preventScroll:true})
  }
  async function changeBatch(action, message) {
    setBatchTask({kind:'scaffolds'})
    try {
      await run(async()=>{
        await api(root+'/batches/'+batch.id+'/'+action,{method:'POST'})
        setDialog(null);onLatest();await refresh()
      },message)
    } finally { setBatchTask(null) }
  }
  function edit(stage, scope, initialGroup, focusMoleculeId, focusedLinked=false) {
    const prior=version?.revision.data
    const initial=prior?copy(prior):{title:'基础 Markush 草稿',scope:'finite',groups:copy(groups),claims:[defaultClaim()],
      case_evidence_ids:[],support_evidence_ids:[],prior_document_ids:[],reason:''}
    if (scope) initial.scope=scope
    delete initial.layering_application
    delete initial.prior_review
    if (!initial.groups.length) initial.groups=[{name:'通式 1',core:candidate,assignments:{},combinations:null}]
    if (stage!==version?.revision.stage) { initial.title=stageName[stage]+'草稿';initial.reason='' }
    initial.case_evidence_ids=[...new Set([...initial.case_evidence_ids,...selectedRefs.filter(item=>item.kind==='case').map(item=>item.id)])]
    initial.support_evidence_ids=[...new Set([...initial.support_evidence_ids,...selectedRefs.filter(item=>item.kind==='support').map(item=>item.id)])]
    setDialog({stage,initial,initialGroup,focusMoleculeId,focusedLinked,baseId:version?.revision.id||null,batchId:batch.id,records:batch.records})
  }
  const canDirectRepair=Boolean(!chainAiPending&&!old&&version&&version.revision.stage===1&&version.job.status==='done'&&
    !version.revision.reviewed_at&&!previewingTotal&&!viewingGroupedReference)
  const onDecide = canDirectRepair && !versionSwitching && !switchingScheme ? async (action, lines)=>{
    if (batchAction) return
    if (draftGroup && row) selectMolecule(row.id,row.line)
    setBatchTask({kind:'assignments',count:lines.length})
    try {
      const result=await api(root+'/revisions/'+revisionId+'/assignment-decisions',{method:'POST',body:{action,lines}})
      await onSaved(result,`已更新 ${lines.length} 个分子的归属决定，并保存为新版本。`)
    } finally { setBatchTask(null) }
  } : null
  const uniqueGroupById=new Map()
  if (canDirectRepair) {
    for (const item of version.revision.data.groups||[]) {
      for (const id of Object.keys(item.assignments||{})) {
        uniqueGroupById.set(id, uniqueGroupById.has(id) ? null : item)
      }
    }
  }
  function repairGroupFor(item) {
    if (!item.id||!canDirectRepair) return null
    const choice=choiceById.get(item.id)
    if (!choice||choice.record.problems.length) return null
    return uniqueGroupById.get(item.id)||null
  }
  function openLinkedGroup(name) {
    edit(1,undefined,name,undefined,true)
  }
  function openLinkedSuggestions(groupName,id) {
    const initial=copy(version.revision.data)
    const target=initial.groups.find(group=>group.name===groupName)
    if (!target||!Object.hasOwn(target.assignments||{},id)) return
    const assignments=target.assignments
    target.assignments=Object.fromEntries([[id,assignments[id]],...Object.entries(assignments).filter(([number])=>number!==id)])
    setDialog({stage:1,initial,initialGroup:groupName,focusMoleculeId:id,focusedLinked:true,
      baseId:version.revision.id,batchId:batch.id,records:batch.records})
  }
  async function submitRules(rules) {
    const result=await saveChange(dialog.baseId,root+'/revisions',
      {...rules,stage:dialog.stage,batch_id:dialog.batchId,parent_id:dialog.baseId})
    setDialog(null);await onSaved(result)
  }
  async function saveLinkedGroup(group,original,repairIds=[]) {
    if (!repairIds.length) return submitRules(withLinkedGroup(group,original))
    const result=await saveChange(dialog.baseId,root+'/revisions/'+dialog.baseId+'/linked-r-splits/save-repair',
      {group,repair_ids:repairIds})
    setDialog(null);await onSaved(result)
  }
  function withLinkedGroup(group, original) {
    const groups=dialog.initial.groups.flatMap(item=>item.name===group.name?(original?[group,original]:[group]):[item])
    if (!original) return {...dialog.initial,groups}
    const claims=dialog.initial.claims.map(claim=>claim.groups?.includes(group.name)
      ? {...claim,groups:claim.groups.flatMap(name=>name===group.name?[name,original.name]:[name])}
      : claim)
    return {...dialog.initial,groups,claims,reason:'串联变量采用新通式，无法按指定键型拆分的分子沿用原通式'}
  }
  async function applyChainReport(jobId,selectedIds) {
    const result=await saveChange(revisionId,root+'/revisions/'+revisionId+'/linked-r-splits/apply-ai',
      {job_id:jobId,selected_ids:selectedIds})
    await onSaved(result)
  }
  async function saveChainRepair(groupName,proposedAssignments,repairIds) {
    const target=version?.revision?.data?.groups?.find(item=>item.name===groupName)
    if (!target) throw new Error('未找到对应的通式分组，请刷新后重试。')
    const result=await saveChange(revisionId,root+'/revisions/'+revisionId+'/linked-r-splits/save-repair',{
      group:{...target,assignments:{...target.assignments,...proposedAssignments}},
      repair_ids:repairIds,
    })
    await onSaved(result)
  }
  const groupedFindings=stage1Structure&&version ? groupFindings(
    [...displayedFindings,...missing.map(id=>({id,missingOnly:true}))],
    repairGroupFor,savedDraft) : null
  const coreGroups=groupedFindings?.filter(item=>item.checkCore)||[]
  const parent=version&&data.versions.find(v=>v.id===version.revision.parent_id && v.batch_id===batch?.id && v.stage===1)
  function reviewCore(item) {
    setDialog({coreReview:item,baseId:revisionId})
  }
  function renderFinding(item,index) {
    const {id}=item
    const repairGroup=repairGroupFor(item)
    if (item.missingOnly) return <div key={'missing-'+id} className="list-row"><div><strong>漏覆盖 · {id}</strong></div>
      <button className="text-button" onClick={()=>locateAssignment(id)}>定位</button>
      {repairGroup&&<button type="button" className="text-button"
        onClick={()=>edit(1,undefined,repairGroup.name,id)}>修正取值</button>}</div>
    const linkedIssues=(item.validationIssues||[]).filter(issue=>issue.group===repairGroup?.name)
    const linkedAssignments=(item.validationAssignments||[]).filter(assignment=>assignment.group===repairGroup?.name)
    return <React.Fragment key={index}><div className="list-row finding-row">
     <div><strong>{item.id?'分子 '+item.id:item.line!=null?`输入第 ${item.line} 行`:item.claim_id||item.group||'规则'}</strong>
      <small>{(item.reasons||[item.reason]).map(reason=>issueName[reason]||reason).join('；')}</small></div>
     {(item.id||item.line!=null)&&<><button className="text-button" onClick={()=>locateAssignment(item.id,item.line,item.atoms?.[0])}>定位</button>
       {repairGroup&&<button type="button" className="button primary small"
         onClick={()=>edit(1,undefined,repairGroup.name,item.id)}>修正取值</button>}
       {repairGroup&&<LinkedCutSuggestionButton group={repairGroup} issues={linkedIssues} assignments={linkedAssignments}
         onClick={()=>openLinkedSuggestions(repairGroup.name,item.id)}/>}</>}</div>
    {!!item.validationIssues?.length&&<ul className="input-issue-locations">
      {item.validationIssues.map((issue,detailIndex)=><li key={detailIndex}>
        <strong>{issue.group||'通式'} · {issue.sites?.length?issue.sites.join('、'):'变量位置待核对'}</strong>：{issue.reason}
      </li>)}
    </ul>}
    {(item.core||item.rebuild||item.atoms?.length>1)&&<details className="inline-details">
      <summary>查看失败结构或对齐位置</summary>
      {item.core&&<p>尝试的骨架 <code>{item.core}</code></p>}
      {!!item.fragments?.length&&<div className="chips">{item.fragments.map((part,i)=><code className="chip" key={i}>{part}</code>)}</div>}
      {item.rebuild&&<p>回拼所得结构 <code>{item.rebuild}</code></p>}
      {item.atoms?.map((match,i)=><button type="button" key={i} className="text-button" onClick={()=>{
        locateAssignment(item.id,item.line,match)
      }}>查看对齐 {i+1}</button>)}
    </details>}
    </React.Fragment>
  }
  const linkedGroup=dialog?.focusedLinked ? dialog.initial.groups.find(item=>item.name===dialog.initialGroup) : null
  const rowIndex=sourceChoices.findIndex(choice=>choice.record===row)
  const draftCheck=previewingTotal ? total.check : previewVersion?.job.result
  const drawingDisabled=Boolean(batchAction||stage1CoverageBusy||switchingScheme||versionSwitching||
    (!version&&buildingCandidates)||!batch?.records?.length)
  const toolbar=(
        <div className="toolbar">
          {!stage1Structure&&version?.job.status==='done'&&<a className="button secondary small" href={'/api'+root+'/revisions/'+version.revision.id+'/word'}><Download size={16}/>导出 Word</a>}
          {stage1Structure&&editVisibleFigures&&group&&<button type="button" className="button secondary small" disabled={batchAction||stage1CoverageBusy||switchingScheme}
            onClick={()=>openGroupFigure(group,groupRef?.label||group.name,previewingTotal)}>
            <Pencil size={14}/>{fixedStructure?'编辑固定结构':'编辑母核 / 变量'}
          </button>}
          {!old&&!previewingTotal&&!viewingGroupedReference&&!waitingForVersion&&(version||!buildingCandidates)&&(
            <button type="button" className="button secondary small" disabled={batchAction||stage1CoverageBusy||switchingScheme}
              onClick={()=>edit(version?.revision.stage||1)}>
              {!(version&&stage1Structure)&&<Pencil size={16}/>}
              {version ? (stage1Structure ? '编辑完整规则' : '编辑规则') : '手动生成草稿'}
            </button>
          )}
          {canDraw&&<section aria-label="整批手绘" id={drawingEntryId} tabIndex={-1}>
            <button type="button" className="button secondary small" disabled={drawingDisabled}
              onClick={()=>drawingRef.current?.openBlank()}><Pencil size={15}/>画通式拆整批</button>
          </section>}
        </div>
  )
  const canRestore=old&&version.revision.batch_id===batch?.id&&Boolean(onRestore)
  return <>
    {old&&<div className="alert warn"><span>正在查看历史版本 {shortId(version.revision.id)}。</span>
      {canRestore&&<button type="button" className="button secondary small" onClick={()=>onRestore(version.revision)}>恢复为此版本</button>}
      {!latestDeferred&&<button type="button" className="text-button" onClick={onLatest}>返回当前版本</button>}</div>}
    {historicalId&&!source&&(historical?.error
      ? <div role="alert" className="alert error">历史批次加载失败。{historical.error}</div>
      : <div role="status" className="alert"><Busy>正在读取历史批次…</Busy></div>)}
    {chainAiPending&&<GenerationProgress job={chainAiJob}/>}
    {processingJob&&<GenerationProgress job={processingJob} onRetry={()=>run(async()=>{
      await api(root+'/jobs/'+processingJob.id+'/retry',{method:'POST'});await refresh()
    })}/>}
    {waitingForVersion&&!processingJob&&<div className="alert" role="status"><Busy>正在打开基础草稿…</Busy></div>}
    {!version&&!waitingForVersion&&!buildingCandidates&&job?.status==='done'&&!groups.length&&!issueCount&&<div className="alert warn">
      暂未生成基础草稿，请查看下方待确认项。
    </div>}
    {stage1Structure&&version?.job.status==='failed'&&<div className="alert error">
      <span>{version.job.error||'基础草稿核算失败。'}</span>
      {!old&&<button type="button" className="button secondary small" onClick={()=>run(async()=>{
        await api(root+'/jobs/'+version.job.id+'/retry',{method:'POST'}); await refresh()
      })}>重试核算</button>}
    </div>}
    {!stage1Structure&&!!retainedStereo.length&&<div className="alert warn">
      提示：{retainedStereo.length} 个分子未标明手性/顺反构型，已按原样纳入。
    </div>}
    {stage1Structure&&partialScope&&<div className="alert warn">当前只核算草稿已列的组合。请核对这些组合是否就是基础稿的全部范围。</div>}
    {stage1Structure ? <Stage1Overview records={source?.records} {...{variableCount,fixedCount,hasAtomVariables}}
      check={draftCheck} alignment={previewingTotal?total.alignment:draftCheck?.alignment} preview={!inDrawingView}
      limitsEnabled={!previewingTotal&&previewVersion?.revision.data.write_combination_limits}
      issues={showDifferences&&inDrawingView?issueCount:0} otherReasons={showDifferences&&inDrawingView?otherReasons.length:0}
      stereoCount={retainedStereo.length} showStereo={()=>{
        const next=retainedStereo.find(r=>r.line>row?.line) || retainedStereo[0]
        selectMolecule(next.id,next.line)
        moleculeCard.current?.scrollIntoView({block:'nearest'})
      }}
      showIssues={()=>differencesRef.current?.focus()}
      showChecks={draft&&(()=>navigationRef.current?.showChecks())}
      showScope={draft&&draftCheck?.draft_scope&&(()=>navigationRef.current?.showScope())}
      showDocument={draft&&(()=>navigationRef.current?.showDocument())}
      drawing={drawingSummary&&<div className="saved-drawing">
        <DrawingSummary summary={drawingSummary} saved/>
        {followUp&&<strong>{followUp.text}</strong>}
      </div>}/>
    : <div className="stats-grid">
      <div className="stat"><div><span>输入分子</span><Atom size={18}/></div><strong>{source?.records.length??'—'}</strong><small>{source?.records.filter(r=>r.problems.length).length||0} 条导入待确认</small></div>
      <div className="stat"><div><span>{hasAtomVariables?'带变量的通式':version?'带 R 位的通式':'带 R 位的候选通式'}</span><Layers size={18}/></div><strong>{variableCount}</strong><small>另有 {fixedCount} 个固定结构</small></div>
        <div className="stat"><div><span>漏覆盖</span><CircleAlert size={18}/></div><strong>{outcome?.missing_ids.length??'—'}</strong><small>{outcome?.complete?'完整枚举':'待完整核算'}</small></div>
        <div className="stat"><div><span>额外覆盖</span><FlaskConical size={18}/></div><strong>{outcome?.extras.length??'—'}</strong><small>{outcome?.exact?'精确覆盖':'相对于导入分子'}</small></div>
    </div>}
    {schemePreview&&!old&&schemePreview.body.expected_head===revisionId&&<Modal
      title={schemePreview.title+'预览'} wide pending={schemeMessage} onClose={()=>{if (!switchingScheme) setSchemePreview(null)}}>
      <div className="scheme-decision">
        <div>
          <strong>当前稿保持不变</strong>
          <p>{schemePreview.reason || (chainAiPending?'AI 辅助归类结束后可采用此方案。':schemePreview.saved
            ? '采用后将回到该方案上次保存的版本。'
            : '采用后生成新草稿，仍需单独确认基础稿。')}</p>
        </div>
        <button type="button" className="button primary small"
          disabled={Boolean(schemePreview.reason)||switchingScheme||versionSwitching||batchAction||chainAiPending}
          onClick={adoptScheme}>{switchingScheme?'正在采用…':'采用此方案'}</button>
      </div>
      <Stage1ClaimPreview draft={schemePreview.draft} source={source} version={schemePreview.saved||version}
        totalCheck={schemePreview.candidate?.check} outcome={schemePreview.saved?.job.result}
        alignment={schemePreview.candidate?.alignment||schemePreview.saved?.job.result?.alignment}
        wordPath={schemePreview.design ? null : schemePreview.saved ? root+'/revisions/'+schemePreview.saved.revision.id+'/word'
          : totalFormulaPath+'/word'+(schemePreview.body.assisted?'?assisted=true':'')}/>
    </Modal>}
    {schemeOriginal&&<Modal title={schemeOriginal.title+'原图'} wide onClose={()=>setSchemeOriginal(null)}>
      <div className="scheme-original">
        <Mol smiles={schemeOriginal.group.core} atoms={schemeOriginal.atoms} monochrome xSites={schemeOriginal.group.x_sites ?? (schemeOriginal.group.x1 ? 1 : 0)} alt={schemeOriginal.title+'结构图'}/>
      </div>
    </Modal>}
    {stage1Structure&&version&&outcome&&showAssistedPanel&&(old||!assistedResponse?.result?.designs?.length)&&
      <AssistedFormulaControls key={revisionId+':assisted'} root={root} path={totalFormulaPath}
        available={canRequestModel} job={assistedJob} response={assistedResponse} selected={showingAssisted}
        reason={programTotal?.model_reason}
        canViewLocal={Boolean(programResponse?.result?.draft)} onPreview={previewStage1Scheme} refresh={refresh}/>}
    {stage1Structure&&!old&&!!version?.structure_locks?.length&&
      <p className="notice">已锁定 {version.structure_locks.length} 处骨架，可在「画通式拆整批」查看或解除。</p>}
    {stage1Structure&&!old&&assistedResponse?.result?.designs?.length>0&&
      <ModelDesignChoices result={assistedResponse.result} onPreview={previewDesign}
        disabled={switchingScheme||versionSwitching} onEdit={canDraw&&!batchAction&&!stage1CoverageBusy?editDesign:null}/>}
    <section className="panel workspace-panel" aria-label="结构与权利要求">
      {/* Incoming comparisons can replace the toolbar while the user is drawing. */}
      {canDraw&&<BatchDrawing drawingRef={drawingRef} autoAdvice={data.chain_ai_auto} root={root} batchId={batch.id}
        initialFormula={followUp?.formula} structureLocks={version?.structure_locks} records={batch.records}
        formulas={version?.revision.data.groups} revisionId={revisionId} {...{openEditor,onSaved}} disabled={drawingDisabled}/>}
      {batchTask?.kind==='scaffolds'&&<ActionStatus floating>正在提交骨架生成任务…</ActionStatus>}
      {batchTask?.kind==='assignments'&&<ActionStatus floating>正在更新 {batchTask.count} 条分子归属…</ActionStatus>}
      {switchingScheme&&!schemePreview&&<ActionStatus floating>{schemeMessage}</ActionStatus>}
      {stage1Structure&&version&&outcome ? <TotalFormulaComparison actions={toolbar} key={batch?.id||project}
      expanded={expandedSchemes} setExpanded={setExpandedSchemes}
      {...{root,version,refresh,viewingUnique,outcome,alreadyUnique,groupedReference,schemes}}
      switchingScheme={switchingScheme||versionSwitching}
      result={total} loadError={response?.error} inputCount={source?.records.length}
      records={source?.records}
      job={totalFormulaJob} current={!old} compact={!compareFormulas}
      onSwitchScheme={previewStage1Scheme} onDesignPreview={previewDesign}
      onDesignEdit={canDraw&&!batchAction&&!stage1CoverageBusy?editDesign:null}
      model={data.stage1_model_available&&!old} modelBusy={['running','queued'].includes(assistedJob?.status)}
      onViewOriginal={setSchemeOriginal}
      onPreview={(mode,groupName)=>choosePreview(mode==='total'&&showingAssisted?'assisted':mode,groupName)}/>
      : <div className="panel-head"><div><h2>{stage1Structure?'通式与分子':'结构与权利要求'}</h2>
        <p>{version?.revision.title||'候选通式与实际取代组合'}</p></div>{toolbar}</div>}
      <div className={'structure-columns'+(draft?' with-draft-document':stage1Structure?' candidate-structures':'')}>
        <div className="structure-card" ref={moleculeCard}><div className="card-heading">
          <div className="structure-title"><h3>原始分子</h3>
          {stage1Structure&&moleculeSmiles&&<button type="button" className="structure-zoom"
            aria-label="放大原始分子" title="放大原始分子" aria-haspopup="dialog"
            onClick={()=>setSchemeOriginal({group:{core:moleculeSmiles},atoms:activeHighlight?.atoms,title:'分子 '+(row?.id||row.line)+' '})}>
            <ZoomIn size={16}/></button>}</div>
          {activeTarget&&
            <button type="button" className="text-button" data-return-to-source onClick={returnToSource}>返回{activeTarget.originLabel}</button>}
          <div className="molecule-picker">
          {stage1Structure&&sourceChoices.length>1&&<button type="button" aria-label="上一分子" disabled={rowIndex<=0}
            onClick={()=>selectMolecule(sourceChoices[rowIndex-1].value)}><ChevronLeft size={16}/></button>}
          <select aria-label="选择分子" value={sourceChoices[rowIndex]?.value||''}
            onChange={e=>selectMolecule(e.target.value)}>
            {!row&&<option value="">选择编号</option>}
            {sourceChoices.map(({record:r,value})=><option key={r.line} value={value}>
              编号 {r.id||'缺失'}{value!==r.id&&` · 第 ${r.line} 行`}
            </option>)}
          </select>
          {stage1Structure&&sourceChoices.length>1&&<button type="button" aria-label="下一分子"
            disabled={rowIndex<0||rowIndex>=sourceChoices.length-1}
            onClick={()=>selectMolecule(sourceChoices[rowIndex+1].value)}><ChevronRight size={16}/></button>}
          </div></div>
          <Mol smiles={moleculeSmiles} atoms={activeHighlight?.atoms} monochrome={stage1Structure} alt={'分子 '+(row?.id||'')}/>
          {candidateAlignment&&<button type="button" className="text-button" onClick={()=>setHighlight(null)}>清除对齐高亮</button>}
          {stage1Structure ? row?.raw&&<details className="structure-smiles" open>
            <summary>原始 SMILES</summary><code className="smiles">{row.raw}</code>
          </details> : <code className="smiles">{row?.raw||'—'}</code>}
          {row?.problems.map(p=><Badge key={p} tone="warn">{issueName[p]||p}</Badge>)}
          {row?.warnings?.includes('unspecified_stereo')&&<Badge tone="warn">未标手性/顺反</Badge>}
          {row&&stage1Structure&&previewVersion?.revision?.id&&!previewingTotal&&
            <InputAssignmentTrace key={previewVersion.revision.id+':'+row.line} line={row.line}
              path={root+'/revisions/'+previewVersion.revision.id+'/input-traces/'+row.line}
              refreshKey={previewVersion.job?.status}
              onDecide={onDecide} busy={batchAction}
              locate={activeTarget}
              onHighlight={atoms=>setHighlight(atoms?.length ? {atoms,order:'raw',line:row.line,revisionId:traceRevision} : null)}
              activeAtoms={candidateAlignment?null:activeHighlight?.atoms}/>}
          {row&&stage1Structure&&version&&!previewingTotal&&!viewingGroupedReference&&
            <AssignmentDecisions key={revisionId} {...{version,onDecide}} busy={batchAction} onLocate={locateAssignment}/>}
        </div>
        <div className="structure-card"><div className="card-heading">
          <div className="structure-title"><h3>{fixedStructure?'固定结构':atomSiteCount(group)?'通式与变量':'通式与 R 位'}</h3>
          {stage1Structure&&group&&(!alreadyUnique||compareFormulas)&&<button type="button" className="structure-zoom"
            aria-label="放大当前结构" title="放大当前结构" aria-haspopup="dialog"
            onClick={()=>setSchemeOriginal({group,title:groupRef?.label||group.name})}>
            <ZoomIn size={16}/></button>}</div>{group&&<Badge>{groupRef?.label||group.name}</Badge>}</div>
          {group ? <><Mol smiles={group.core} xSites={atomSiteCount(group)} monochrome={stage1Structure} alt={fixedStructure?'固定结构':'通式骨架'}
            onEdit={editVisibleFigures ? ()=>openGroupFigure(group,groupRef?.label||group.name,previewingTotal) : undefined}
            editLabel="编辑当前通式或固定结构"/>
            {stage1Structure ? <>
              <details className="structure-smiles">
                <summary>{fixedStructure?'结构 SMILES':'骨架 SMILES'}</summary><code className="smiles">{group.core}</code>
              </details>
              {groupCombos&&<FormulaSubstituents key={JSON.stringify([group.name,row?.id])} combinations={groupCombos}
                hasAtoms={Boolean(atomSiteCount(group))} assignment={group.assignments[row?.id]} moleculeId={row?.id} draftFragments={draft?.fragments} siteLabels={groupRef?.site_labels}/>}
            </> : <>
              <code className="smiles">{group.core}</code>
              <div className="chips">{group.assignments[row?.id]?.map((fragment,i)=><span className="chip fragment" key={i}>{fragment}</span>)}</div>
            </>}
          </> : <p className="muted">当前分子尚未分配通式。</p>}
        </div>
        {!draft&&(!stage1Structure||version)&&<div className="structure-card draft-preview"><div className="card-heading"><h3>权利要求草稿</h3><FileText size={17}/></div>
          {version ? <>
            <div className="version-meta"><Badge tone={outcome?.exact?'good':outcome?.complete?'':'warn'}>{outcome?.exact?
              '精确覆盖':partialScope?'部分核算':outcome?.complete?'已核算':version.job.progress}</Badge>
              <code>{shortId(version.revision.id)}</code></div>
            {version.claims.map(claim=>{
              const range=ranges.get(claim.id)
              const relation={independent:'独立项',subset:'母项的真子集',equal:'与母项范围相同',
                outside_parent:'超出母项',empty:'空范围',partial:'待人工核对'}[range?.relation]
              return <div key={claim.id} className="claim-preview"><Badge>{claim.id}</Badge>
                <div>
                  {claim.title&&<strong>{claim.title}</strong>}
                  <p>{claim.lead}，适用通式 {claim.groups.join('、')}。{claim.text}</p>
                  {range&&version.revision.stage>=2&&<small className="claim-scope">{range.complete?'':'部分核算 · '}{range.structure_count} 个结构 · {relation}</small>}
                </div>
              </div>
            })}
          </> : <><p>生成和核算完成后，在这里查看基础草稿。</p>
            <div className="draft-placeholder"><i/><i/><i/></div></>}
        </div>}
      </div>
      {draft&&<Stage1ClaimPreview navigationRef={navigationRef} key={previewVersion.revision.id+':'+(showingAssisted?'assisted':previewingTotal?'total':'saved')}
        {...{draft,source}} version={previewVersion} outcome={previewVersion.job.result}
        selectedGroup={group?.name} onSelectGroup={selectDraftGroup} onLocate={locateAssignment}
        onEditFigure={editVisibleFigures ? (item,fragment,location,initialMode)=>openDraftFigure(item,fragment,previewingTotal,location,initialMode) : undefined}
        onEditLinked={editLinkedRules ? openLinkedGroup : undefined}
        coreGroups={coreGroups} onReviewCore={reviewCore}
        continuationPath={!showingAssisted&&!previewingTotal&&!viewingGroupedReference&&!versionSwitching&&version?.can_continue_scope
          ? root+'/revisions/'+revisionId+'/scope/continue' : null}
        onScopeRefresh={async()=>{onScopeRefresh();await refresh()}}
        limitsPath={root+'/revisions/'+revisionId+'/combination-limits'}
        onToggleLimits={editLinkedRules&&!version?.revision.reviewed_at&&variableCount>0 ? toggleCombinationLimits : undefined}
        limitsBusy={batchAction||stage1CoverageBusy}
        limitsEnabled={Boolean(previewVersion?.revision?.data?.write_combination_limits)}
        issueCount={stage1Structure&&!previewingTotal&&!viewingGroupedReference ? issueCount : 0}
        linkedSplitPath={editLinkedRules ? root+'/revisions/'+previewVersion.revision.id+'/linked-r-splits' : null}
        chainAiJob={chainAiJob}
        chainReport={previewingTotal||viewingGroupedReference?null:previewVersion?.linked_chain_report}
        onApplyChain={editLinkedRules&&!version.revision.reviewed_at?applyChainReport:undefined}
        onSaveChainRepair={editLinkedRules&&!version.revision.reviewed_at?saveChainRepair:undefined}
        onRemoveSplit={!previewingTotal&&editSavedFigures ? removeFragmentSplit : undefined}
        schemeLabel={schemeLabel}
        comparing={compareFormulas}
        totalCheck={previewingTotal?total.check:null}
        alignment={previewingTotal?total.alignment:previewVersion.job.result?.alignment}
        wordPath={previewingTotal?totalFormulaPath+'/word'+assistedQuery:
          root+'/revisions/'+previewVersion.revision.id+'/word'+(previewVersion.automatic_grouping?'?grouped_preview=true':'')}/>}
      {!viewingGroupedReference&&version?.references.length>0&&<details className="inline-details revision-evidence">
        <summary>引用与本案依据 · {version.references.length} 条</summary>
        {version.references.map(ref=><div className="list-row" key={ref.id}><div>
          <strong>{ref.title} · {ref.label}</strong>
          <small>{kindName[ref.kind] || '历史引用'} · {shortId(ref.id)}</small></div>
          {ref.document_id&&<a href={fileUrl(project,ref.document_id,ref.page)} target="_blank" rel="noreferrer">原件第 {ref.page} 页</a>}
        </div>)}
        {version.revision.data.reason&&<p>修改理由 · {version.revision.data.reason}</p>}
      </details>}
      {version && !old && !previewingTotal && !viewingGroupedReference && !chainAiPending && <div className="panel-bottom">
        {version.revision.reviewed_at ? <Badge tone={stage1ReviewBlock?'warn':'good'}>{stage1ReviewBlock?'已审核 · 差异待核对':version.revision.reviewed_locally?'本机已确认':'IP 已确认'}</Badge> : !reviewable ? <span className="muted">由项目审核人确认本版本。</span> : <>
          {stage1ReviewBlock&&<span className="muted">{version.job.status==='done'?'请核对变量、片段及成文范围。带差异确认会保留待核对状态。':'核算完成后可确认本版本。'}</span>}
          {!stage1ReviewBlock&&savedDraft?.text_audit?.ok===false&&<span className="muted">当前有成文待核对项，可核对或带差异确认继续。</span>}
          {canRecheckListed&&<button type="button" className="button secondary small" onClick={()=>edit(1,'finite')}>按已列组合重算</button>}
          <button className="button secondary small"
            disabled={versionSwitching||version.job.status!=='done'||
              (version.revision.stage===2&&outcome?.scope==='finite'&&(!outcome.complete||outcome.claim_issues.length>0||outcome.missing_ids.length>0))}
            onClick={()=>setDialog({review:true,baseId:revisionId,resultDigest,
              differences:version.revision.stage===1&&(stage1ReviewBlock||savedDraft?.text_audit?.ok===false)})}>
            <Check size={16}/>{version.revision.stage===1&&(stage1ReviewBlock||savedDraft?.text_audit?.ok===false)?'带差异确认':'确认本版本'}</button>
        </>}
        {reviewable&&version.revision.reviewed_at&&version.revision.stage===1&&<>
          <button type="button" className="button primary small" disabled={!onLayering} onClick={onLayering}
            aria-describedby={onLayering?undefined:'layering-development-notice'}>
            进入分层撰写<ArrowRight size={15}/>
          </button>
          {onPrior&&<button type="button" className="button secondary small" onClick={onPrior}>
            进入{stageName[3]}<ArrowRight size={15}/>
          </button>}
          {!onLayering&&<span className="muted layering-development-notice" id="layering-development-notice">分层撰写功能开发中。</span>}
        </>}
        {reviewable&&version.revision.reviewed_at&&version.revision.stage===2&&onPrior&&
          <button type="button" className="button primary small" onClick={onPrior}>
            进入{stageName[3]}<ArrowRight size={15}/>
          </button>}
      </div>}
    </section>
    {(showDifferences||showCandidateTools)&&<div className={showDifferences&&showCandidateTools?'two-col lower-panels':'lower-panels'}>
      {showDifferences&&<section className="panel" ref={differencesRef} tabIndex={-1}><div className="panel-head"><div>
        <h2>{groupedFindings?'分子归类与覆盖核对':'待确认与覆盖差异'}</h2>
        <p>{groupedFindings?.length?`按通式和主要原因分为 ${groupedFindings.length} 组，每个分子只计一次。`
          :scope?'按输入编号核对归组，按权利要求核算成文范围。':'按编号、位置和结构查看。'}</p></div>
        <Badge tone={findings.length||missing.length?'warn':scope?'':'good'}>
          {stage1Structure&&issueCount ? `${issueCount} 条分子待核对` : scope&&!otherReasons.length
            ? '输入编号归组 · 暂无差异或待确认项' : `${issueCount||otherReasons.length} 项待确认`}
        </Badge></div>
        {scope&&<div className="list-row" role="group" aria-label="成文范围核算摘要">
          <strong>成文范围</strong>
          <Badge tone={scopeNotice?'warn':''}>{scopeNotice||'已核完，未发现额外结构'}</Badge>
        </div>}
        {followUp&&<div className="list-row"><span>{followUp.text}</span>
          <a href={'#'+drawingEntryId}>返回手绘继续核对</a></div>}
        {job && ['queued','running'].includes(job.status)&&!version&&<div className="panel-padding"><Busy>{job.progress}</Busy></div>}
        {!hasFindings&&!scope&&<Empty title="暂无差异或待确认项" Icon={Check}/>}
        {hasFindings&&<div className="findings">
            {groupedFindings ? groupedFindings.map(item=>
              <FindingGroup key={revisionId+item.key} item={item} onLinked={openLinkedGroup} onCore={reviewCore}
                onRules={name=>edit(1,undefined,name)} renderRow={renderFinding}/>) :
              <>{displayedFindings.map(renderFinding)}{missing.map(id=>renderFinding({id,missingOnly:true}))}</>}
            {otherReasons.length>0&&<details className="inline-details"><summary>条款与通式核对原因</summary>
              <ul>{otherReasons.map(reason=><li key={reason}>{issueName[reason]||reason}</li>)}</ul>
            </details>}
            {outcome?.extras.map(item=><details key={item.smiles} className="inline-details"><summary>额外覆盖 · {item.group}</summary>
              <Mol smiles={item.smiles} compact monochrome={stage1Structure}/><code>{item.smiles}</code><p>{item.fragments.join(' | ')}</p></details>)}
          </div>}
        {version?.delta&&<div className="panel-padding"><div className="chips"><Badge>保留 {version.delta.retained_ids.length}</Badge>
          <Badge>新增 {version.delta.added_structures.length}</Badge><Badge tone="warn">移除 {version.delta.removed_structures.length}</Badge></div>
          {!!version.delta.excluded_ids.length&&(stage1Structure
            ? <details className="inline-details"><summary>排除输入编号（{version.delta.excluded_ids.length}）</summary>
              <p>{version.delta.excluded_ids.join('、')}</p></details>
            : <p>排除输入编号 {version.delta.excluded_ids.join('、')}</p>)}</div>}
      </section>}
      {showCandidateTools&&<section className="panel"><div className="panel-head"><div><h2>{outcome?.prior_comparison?.length?'指定现有技术对照':'候选骨架'}</h2>
        <p>{outcome?.prior_comparison?.length?'命中结果用于定位证据。':'可使用已标注 R 位的骨架重做拆分。'}</p></div>
        {!old&&!version&&!waitingForVersion&&batch ? <button type="button" className="button secondary small"
          disabled={buildingCandidates||batchAction} onClick={()=>changeBatch('regenerate-scaffolds','候选骨架已重新排队。')}>
          重新生成候选</button> : <Layers size={19}/>}</div>
        {outcome?.prior_comparison?.map(item=><details className="inline-details" key={item.claim_id+item.document_id}>
          <summary>{item.claim_id} · {item.title} · {{structure_hit:'明确结构命中',manual_required:'待人工核查',no_hit_in_confirmed_structures:'已录入结构未命中'}[item.status]}</summary>
          {item.matches.map(match=><div className="list-row" key={match.evidence_id}><div><strong>{match.label}</strong><small>{match.smiles}</small></div>
            <a target="_blank" rel="noreferrer" href={fileUrl(project,item.document_id,match.page)}>第 {match.page} 页</a></div>)}
          <a className="text-button" target="_blank" rel="noreferrer" href={fileUrl(project,item.document_id)}>查看对比原件</a>
        </details>)}
        {!outcome?.prior_comparison?.length&&proposal.map(item=><React.Fragment key={item.id}><div className="list-row">
          <div><strong>{item.id} · {item.core||'指定骨架'}</strong><small>{item.method==='fixed_structure'?'单分子固定结构':item.groups.length+' 组候选结构'} · {item.pending.length} 条待确认</small>
          {item.search_limited&&<small>公共骨架搜索达到时限，按当前候选继续核对</small>}</div>
          {!old&&item.core&&!item.groups.some(group=>atomSiteCount(group))&&<button type="button" className="text-button" onClick={()=>fillCore(item.core)}>填入骨架</button>}</div>
          {!version&&item.alternatives?.length>0&&<details className="inline-details">
            <summary>比较通式 · {item.input_ids.length} 个分子均通过回拼与覆盖核算</summary>
            {[item,...item.alternatives].map(option=><div className="list-row" key={option.id}>
              <div><strong>{option.id}</strong><small>{option.groups[0].core}</small></div>
              <button type="button" className="text-button" aria-label={'使用候选 '+option.id}
                disabled={chosen(item).id===option.id} onClick={()=>{
                  setChoices(previous=>({...previous,[item.id]:option.id}))
                  selectMolecule(item.input_ids[0])
                }}>{chosen(item).id===option.id?'当前使用':'用于基础稿'}</button>
            </div>)}
          </details>}
        </React.Fragment>)}
        {(candidateError||job?.status==='failed')&&<p className="panel-padding field-error">{candidateError||job.error}</p>}
        {!old&&<form className="panel-padding custom-core" onSubmit={e=>{e.preventDefault();run(async()=>{
          await api(root+'/batches/'+batch.id+'/decompose',{method:'POST',body:{core:candidate}})
          await refresh()
        },'指定骨架已排队。')}}>
          <Field label="指定骨架"><div className="input-action"><input ref={coreInput} aria-label="指定骨架 SMILES" value={candidate} onChange={e=>setCandidate(e.target.value)} required placeholder="支持 [*:1]、[R1]、R1、* 或 ChemDraw SMILES"/>
            <button className="button secondary small" type="button" aria-label="绘制指定骨架"
              onClick={()=>openEditor(candidate,setCandidate,{formulaInput:stage1Structure,title:'绘制指定骨架'})}><Pencil size={14}/>绘制</button></div></Field>
          <button className="button secondary small" disabled={!candidate}>重新拆分</button></form>}
      </section>}
    </div>}
    {confirmation}
    {dialog?.coreReview&&dialog.baseId===revisionId&&canDirectRepair&&<CoreReview
      item={dialog.coreReview} parentPath={parent?root+'/revisions/'+parent.id:null}
      onClose={()=>setDialog(null)} onRestore={onRestore}
      onEdit={item=>openGroupFigure(item,savedDraft.structures[item.name]?.label||item.name,false)}/>}
    {linkedGroup&&<LinkedRDialog group={linkedGroup} splitPath={root+'/revisions/'+dialog.baseId+'/linked-r-splits'}
      hasClaimRestrictions={dialog.initial.claims.some(claim=>Object.hasOwn(claim.combinations||{},linkedGroup.name))}
      openEditor={openEditor}
      onClose={()=>setDialog(null)} onSave={saveLinkedGroup}
      onFullRules={group=>setDialog({...dialog,initial:withLinkedGroup(group),focusedLinked:false})}/>}
    {dialog?.initial&&!linkedGroup&&<RuleEditor initial={dialog.initial} initialGroup={dialog.initialGroup} focusMoleculeId={dialog.focusMoleculeId} stage={dialog.stage}
      firstDraft={!dialog.baseId&&dialog.stage===1} batchId={dialog.batchId} records={dialog.records}
      existingRefs={version?.references||[]} candidates={proposal} {...{data,root,selectedRefs,openEditor,refresh}} onClose={()=>setDialog(null)}
      onSubmit={submitRules}/>}
    {dialog?.review&&<Modal title={dialog.differences?'带差异确认基础稿':'记录人工复核'} pending={dialog.saving&&'正在记录复核结果…'} onClose={()=>{if (!dialog.saving) setDialog(null)}}><form className="dialog-form" onSubmit={e=>{
      e.preventDefault()
      if (dialog.saving||staleReview) return
      const form=new FormData(e.currentTarget)
      const note=form.get('note')
      const acknowledge_differences=Boolean(dialog.differences && form.get('acknowledge_differences'))
      setDialog({...dialog,saving:true,error:null})
      run(async()=>{
        try {
          await api(root+'/revisions/'+dialog.baseId+'/review',{method:'POST',
            body:{note,acknowledge_differences,expected_result_digest:dialog.resultDigest}})
        } catch (error) {
          setDialog({...dialog,error:error.message})
          throw error
        }
        setDialog(null);await refresh()
        if (version.revision.stage===1 && onLayering) onLayering()
      },acknowledge_differences?'已记录人工复核，差异仍待核对。':version.revision.stage===1&&onLayering?'已确认基础稿，正在进入分层撰写。':'已记录人工复核。')}}>
      {staleReview?<div className="alert warn" role="alert">版本或核验依据已更新，请关闭窗口后重新核对。</div>:
        dialog.error&&<div className="alert error" role="alert">{dialog.error}</div>}
      {!staleReview&&dialog.differences&&<div className="alert warn review-differences" role="status">
        <strong>整稿回拼一致 {outcome?.verified_ids?.length??0} / {source?.records.length??'—'}</strong>
        {!!outcome?.missing_ids?.length&&<span>已列组合漏覆盖 {outcome.missing_ids.length} 条</span>}
        {!!outcome?.extras?.length&&<span>已列组合额外覆盖 {outcome.extras.length} 个结构</span>}
        {!!report?.issues.length&&<span>变量和片段有 {report.issues.length} 项待核对</span>}
        {outcome?.alignment&&(outcome.alignment.status!=='consistent'||!!outcome.alignment.review_ids?.length||
          !!outcome.alignment.unassessed_ids?.length)&&<span>连接位置待核对</span>}
        {savedDraft?.text_audit?.ok===false&&<span>正文表述待核对</span>}
        <span>成文范围 · {scopeWarnings(outcome?.draft_scope)||(outcome?.draft_scope?'已核完':'未核验')}</span>
        <p>确认后本版不能直接续算或修改组合限定，差异仍保留。也可取消确认，直接导出待核对稿。</p>
      </div>}
      {!staleReview&&!dialog.differences&&version?.revision.stage===1&&<p>请确认本版通式、取值归属和成文范围符合撰写意图。确认后如需调整，请另存新版本。</p>}
      {dialog.differences&&<label className="check-inline">
        <input type="checkbox" name="acknowledge_differences" required/>
        <span>已知悉以上差异，继续确认本版本</span>
      </label>}
      {!!retainedStereo.length&&<p>本版有 {retainedStereo.length} 个分子未标明手性/顺反构型，已按原样纳入，请核对后确认。</p>}
      <Field label={version?.revision.stage===3?'复核依据或处理结论':'复核说明（选填）'}><textarea name="note" rows={4} required={version?.revision.stage===3}/></Field>
      <button className="button primary" disabled={staleReview||dialog.saving}>{dialog.saving?'正在确认…':version?.revision.stage===1&&onLayering?'确认并进入分层撰写':'确认版本'}</button></form></Modal>}
  </>
}


import React, { useEffect, useMemo, useRef, useState } from 'react'
import { shortId } from './api'

const kinds = {
  lock: {
    status: '已锁定拆分结果', apply: '锁定当前拆分结果', clear: '解除锁定',
    effect: '后续编辑需保留当前切口和取值。仅在能确认位置不变时允许重编号。',
    undo: '解除后可再次调整这些分子的切口和取值。',
  },
  reject_history: {
    status: '已忽略上次拆分位置', apply: '忽略上次拆分位置', clear: '允许沿用上次拆分位置',
    effect: '不再套用旧切口。仍可按当前图重新拆分或手动填写取值。',
    undo: '撤销后，重新拆分时可再次参考历史切口。',
  },
}

function DecisionButton({action, kind, lines, onDecide, busy, position, batch = false}) {
  const [error, setError] = useState('')
  const label = action === 'clear' ? kinds[kind].clear : kinds[kind].apply
  async function submit() {
    if (busy || !lines.length) return
    setError('')
    try { await onDecide(action, lines,position?.()) }
    catch (error) { setError(error.message) }
  }
  return <>
    <button type="button" className="button secondary small" disabled={busy || !lines.length}
      title={!lines.length?'请先勾选要处理的分子':undefined} onClick={submit}>
      {label}{batch && `（${lines.length} 条）`}
    </button>
    {error && <span className="field-error" role="alert">{error}</span>}
  </>
}

export function TraceDecision({trace, line, onDecide, busy}) {
  const decision = trace.decision
  const action = onDecide && trace.decision_actions?.[0]
  const kind = decision?.kind || action
  const info = kinds[kind]
  if (!info) return null
  return <div className="assignment-decision">
    {decision && <strong>{info.status} · 来源版本 {shortId(decision.source_revision)}</strong>}
    {action && <>
      <span>{action === 'clear' ? info.undo : info.effect}操作将生成新版本。</span>
      <DecisionButton {...{action, kind, onDecide, busy}} lines={[line]}/>
    </>}
  </div>
}

function DecisionRows({group, groups, onLocate, onDecide, busy, resume}) {
  const [selection, setSelection] = useState(new Set())
  const [filter, setFilter] = useState(resume?.filter||'')
  const list=useRef(null)
  useEffect(()=>{
    if(!resume||!list.current)return
    list.current.scrollTop=resume.top
    list.current.closest('details')?.scrollIntoView({block:'nearest'})
  },[resume])
  const {kind, action, rows} = group
  const info = kinds[kind]
  const assignmentById = useMemo(()=>{
    const values = new Map()
    for (const g of groups) {
      for (const [id, terms] of Object.entries(g.assignments)) {
        values.set(id, [g.name, ...terms].join(' · '))
      }
    }
    return values
  },[groups])
  const needle = filter.trim().toLowerCase()
  const visible = rows.filter(row => !needle ||
    [row.id, assignmentById.get(row.id)].some(text => text?.toLowerCase().includes(needle)))
  const selectable = visible.filter(item => item.enabled)
  const lines = selectable.filter(item => selection.has(item.line)).map(item => item.line)
  const canSelect = rows.some(item => item.enabled)
  function toggle(line) {
    const next = new Set(selection)
    if (next.has(line)) next.delete(line)
    else next.add(line)
    setSelection(next)
  }
  return <>
    {canSelect && <span>{action === 'clear' ? info.undo : info.effect}勾选分子后可一次保存为新版本。</span>}
    {(rows.length > 8||!!filter) && <input type="search" aria-label="筛选分子拆分结果" placeholder="按编号、通式或取值筛选"
      value={filter} disabled={busy} onChange={e=>{setFilter(e.target.value);setSelection(new Set())}}/>}
    {canSelect && <label className="check-inline">
      <input type="checkbox" disabled={busy || !selectable.length}
        checked={!!selectable.length && lines.length === selectable.length}
        onChange={e=>setSelection(new Set(e.target.checked ? selectable.map(row=>row.line) : []))}/>
      全选当前列表（{selectable.length} 条）
    </label>}
    <div className="assignment-decision-rows" ref={list}>
      {!visible.length && <span className="muted">没有匹配的分子。</span>}
      {visible.map(row=><div key={row.line}>
        {row.enabled && <input type="checkbox" aria-label={`选择编号 ${row.id} 第 ${row.line} 行`}
          disabled={busy} checked={selection.has(row.line)} onChange={()=>toggle(row.line)}/>}
        <button type="button" className="text-button" onClick={()=>onLocate(row.id, row.line)}
          aria-label={'定位编号 '+row.id}>编号 {row.id}</button>
        <span className="muted">第 {row.line} 行{row.source_revision && ' · 来源版本 '+shortId(row.source_revision)}</span>
        <span className="assignment-values">{assignmentById.get(row.id)}</span>
      </div>)}
    </div>
    {canSelect && <DecisionButton {...{action, kind, lines, onDecide, busy}} position={()=>({filter,kind,top:list.current.scrollTop})} batch/>}
  </>
}

export function AssignmentDecisions({version, onLocate, onDecide, busy, decision}) {
  const target=decision?.kind&&(decision.action==='clear'?'':'clear-')+decision.kind
  const [opened, setOpened] = useState(!!target)
  const [selected, setSelected] = useState(target)
  const decisions = version.assignment_decisions || []
  const options = onDecide ? version.assignment_decision_options || [] : []
  const clearable = new Set(options.filter(row=>row.action === 'clear').map(row=>row.line))
  // Keep locks and history exclusions separate, including when undoing a decision.
  const existing = Object.keys(kinds).map(kind=>({
    key: 'clear-'+kind, kind, action: 'clear', label: kinds[kind].status,
    rows: decisions.filter(row=>row.kind === kind).map(row=>({...row, enabled:clearable.has(row.line)})),
  })).filter(group=>group.rows.length)
  const available = Object.keys(kinds).map(kind=>({
    key: kind, kind, action: kind, label: kinds[kind].apply,
    rows: options.filter(row=>row.action === kind).map(row=>({...row, enabled:true})),
  })).filter(group=>group.rows.length)
  if (!existing.length && !available.some(group=>group.rows.length > 1))
    return decision?.note?<strong role="status">{decision.note}</strong>:null
  const groups = [...existing, ...available]
  const group = groups.find(item=>item.key===selected) || groups[0]
  const summary = existing.map(item=>item.label+' '+item.rows.length+' 条').join(' · ')
  return <details className="inline-details assignment-decisions" open={opened} onToggle={e=>setOpened(e.currentTarget.open)}>
    <summary>{opened&&decision?.note?<span role="status">{decision.note}</span>:summary||'批量设置分子拆分结果'}</summary>
    {opened && <div className="assignment-decision">
      {groups.length > 1 && <select aria-label="选择分配结果列表" value={group.key} disabled={busy}
        onChange={e=>setSelected(e.target.value)}>
        {groups.map(item=><option key={item.key} value={item.key}>{item.label}（{item.rows.length} 条）</option>)}
      </select>}
      {groups.length===1 && !existing.length && <strong>{group.label}</strong>}
      <DecisionRows key={group.key} resume={group.key===target?decision:null} {...{group, onLocate, onDecide, busy}} groups={version.revision.data.groups}/>
    </div>}
  </details>
}

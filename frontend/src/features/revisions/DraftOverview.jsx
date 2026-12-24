import { missingLabel } from '../../app/workspaceStatus'
import React from 'react'
import { CircleAlert, FileText } from 'lucide-react'

export function scopeWarnings(scope,drawing) {
  if (!scope) return ''
  const notes=[]
  const extra=scope.extra_count ?? scope.extra_examples?.length
  const partial=!scope.complete || scope.work_limited
  if (partial) notes.push('尚未核完')
  if (extra) notes.push(`发现${partial || scope.extra_count==null?'至少':''} ${extra} 个额外结构`)
  if (scope.missing_ids?.length) notes.push(missingLabel(scope.missing_ids,drawing))
  if (scope.unverified_ids?.length) notes.push(`${scope.unverified_ids.length} 条尚未核实`)
  if (!notes.length&&(scope.review?.length||scope.input_issue_count)) notes.push('有待核对项')
  return notes.join(' · ')
}

// Detailed counts belong in the scope inspector and the confirmation dialog.
function scopeAlert(scope,drawing) {
  if (!scope) return ''
  const notes = []
  if (scope.missing_ids?.length) notes.push(missingLabel(scope.missing_ids,drawing))
  if (!scope.complete || scope.work_limited || scope.unverified_ids?.length) notes.push('覆盖范围尚未核验完')
  if (!notes.length && (scope.review?.length || scope.input_issue_count)) notes.push('覆盖范围待确认')
  return notes.join(' · ')
}

export default function Stage1Overview({records,variableCount,fixedCount,hasAtomVariables,check,alignment,
  drawing,issues,otherReasons,limitsEnabled,showIssues,showScope,showDocument,showChecks,preview,
  stereoCount,showStereo}) {
  const count=records?.length??'—'
  const verified=check?.verified_ids?.length ?? check?.verified
  const scope=check?.draft_scope
  const warning=scopeAlert(scope,check?.drawing_summary)
  const extra=Boolean(scope?.extra_count || scope?.extra_examples?.length)
  const scopeHint=[warning,extra&&'草稿还覆盖了输入以外的结构'].filter(Boolean).join(' · ')
  const positionPending=alignment && (alignment.status!=='consistent'||alignment.review_ids?.length||alignment.unassessed_ids?.length)
  const importCount=records?.filter(r=>r.problems?.length).length
  const problem=issues ? `核对 ${issues} 条分子` : otherReasons ? `查看 ${otherReasons} 项待办` : null
  return <div className="stage1-overview">
    <div className="stats-grid stage1-stats">
      {preview&&<b>方案预览</b>}
      <div className="stat">输入条数 <strong>{count}</strong>
        {!!importCount&&<small>{importCount} 条导入待确认</small>}</div>
      <div className="stat">{hasAtomVariables?'变量通式':'通式'} <strong>{variableCount}</strong>
        {!!fixedCount&&<span>固定结构 {fixedCount}</span>}</div>
      <div className="stat" title={check?.exact?'逐个分子还原一致':undefined}>整稿还原 <strong>{verified!=null?`${verified} / ${count}`:'—'}</strong></div>
      {scope&&<div className="stat">系统正文覆盖 <strong>{scope.covered_ids.length} / {count}</strong>
        {limitsEnabled&&<span>已限定组合</span>}</div>}
      {!!stereoCount&&<button type="button" className="text-button stereo-next" onClick={showStereo}
        title="按原样纳入，点此逐条定位未标明手性或顺反构型的分子">{stereoCount} 条未标手性/顺反</button>}
      <div className="overview-links">
        {showScope&&<button type="button" className={'text-button'+(scopeHint?' scope-alert':'')}
          title={scopeHint||undefined} onClick={showScope}>
          {scopeHint&&<CircleAlert size={15} aria-hidden="true"/>}查看权利要求覆盖范围</button>}
        {showDocument&&<button type="button" className="text-button" onClick={showDocument}>
          <FileText size={15}/>查看权利要求草稿</button>}
      </div>
    </div>
    {drawing}
    {(warning || !!positionPending || problem)&&<div className="stage1-attention">
      <CircleAlert size={16} aria-hidden="true"/>
      {problem&&<button type="button" className="text-button" onClick={showIssues}>{problem}</button>}
      {!!positionPending&&(showChecks
        ? <button type="button" className="text-button" onClick={showChecks}>取代基连接位置待确认</button>
        : <strong>取代基连接位置待确认</strong>)}
      {warning&&<strong>{warning}</strong>}
    </div>}
  </div>
}

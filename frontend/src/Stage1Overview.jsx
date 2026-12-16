import React from 'react'
import { CircleAlert, FileText } from 'lucide-react'
import { simpleFragmentName } from './FormulaSubstituents'

export function scopeWarnings(scope) {
  if (!scope) return ''
  const notes=[]
  const extra=scope.extra_count ?? scope.extra_examples?.length
  const partial=!scope.complete || scope.work_limited
  if (partial) notes.push('尚未核完')
  if (extra) notes.push(`发现${partial || scope.extra_count==null?'至少':''} ${extra} 个额外结构`)
  if (scope.missing_ids?.length) notes.push(`${scope.missing_ids.length} 条未覆盖`)
  if (scope.unverified_ids?.length) notes.push(`${scope.unverified_ids.length} 条尚未核实`)
  if (!notes.length&&(scope.review?.length||scope.input_issue_count)) notes.push('有待核对项')
  return notes.join(' · ')
}

function scopeProgress(scope) {
  const checks=scope.claim_checks || []
  const checked=scope.checked_combinations
  if (checked==null) return ''
  // Only quote a denominator for a known domain. A partial scan is not a count of structures.
  const total=checks.length && checks.every(row=>Number.isSafeInteger(row.candidate_combinations))
    ? checks.reduce((n,row)=>n+row.candidate_combinations,0) : null
  return `已核 ${checked}${total!=null&&total>=checked?' / '+total:''} 组`
}

function extraPair(scope) {
  if (scope.extra_count!==1) return null
  const parts=scope.extra_examples?.[0]?.fragments
  if (parts?.length!==2 || !parts.every(p=>typeof p==='string' && simpleFragmentName(p))) return null
  const sites=parts.map(p=>p.match(/\[(?:\d+)?\*:(\d+)\]/)?.[1])
  if (sites.some(s=>!s)||sites[0]===sites[1]) return null
  return (Number(sites[0])<Number(sites[1])?parts:[...parts].reverse()).map(simpleFragmentName).join(' × ')
}

export default function Stage1Overview({records,variableCount,fixedCount,hasAtomVariables,check,alignment,
  drawing,issues,otherReasons,limitsEnabled,showIssues,showScope,showDocument,showChecks,preview,
  stereoCount,showStereo}) {
  const count=records?.length??'—'
  const verified=check?.verified_ids?.length ?? check?.verified
  const scope=check?.draft_scope
  const warning=scopeWarnings(scope)
  const progress=scope&&scopeProgress(scope)
  const positionPending=alignment && (alignment.status!=='consistent'||alignment.review_ids?.length||alignment.unassessed_ids?.length)
  const importCount=records?.filter(r=>r.problems?.length).length
  const problem=issues ? `核对 ${issues} 条分子` : otherReasons ? `查看 ${otherReasons} 项待办` : null
  return <div className="stage1-overview">
    <div className="stats-grid stage1-stats">
      {preview&&<b>方案预览</b>}
      <div className="stat">输入分子 <strong>{count}</strong>
        {!!importCount&&<small>{importCount} 条导入待确认</small>}</div>
      <div className="stat">{hasAtomVariables?'变量通式':'通式'} <strong>{variableCount}</strong>
        {!!fixedCount&&<span>固定结构 {fixedCount}</span>}</div>
      <div className="stat" title={check?.exact?'逐编号回拼一致':undefined}>整稿回拼 <strong>{verified!=null?`${verified} / ${count}`:'—'}</strong></div>
      {scope&&<div className="stat">成文命中 <strong>{scope.covered_ids.length} / {count}</strong>
        {limitsEnabled&&<span>已限定组合</span>}</div>}
      {scope&&!warning&&progress&&<span className="scope-progress">成文范围{scope.complete?'已核完':''} · {progress}</span>}
      {!!stereoCount&&<button type="button" className="text-button stereo-next" onClick={showStereo}
        title="按原样纳入，点此逐条定位未标明手性或顺反构型的分子">{stereoCount} 条未标手性/顺反</button>}
      {showDocument&&<button type="button" className="text-button jump-document" onClick={showDocument}>
        <FileText size={15}/>查看正文</button>}
    </div>
    {drawing}
    {(warning || !!positionPending || problem)&&<div className="stage1-attention">
      <CircleAlert size={16} aria-hidden="true"/>
      {problem&&<button type="button" className="text-button" onClick={showIssues}>{problem}</button>}
      {!!positionPending&&(showChecks
        ? <button type="button" className="text-button" onClick={showChecks}>连接位置待核对</button>
        : <strong>连接位置待核对</strong>)}
      {warning&&<>
        <strong>成文范围{scope.complete&&!scope.work_limited?'已核完':''} · {warning}</strong>
        {progress&&<span>{progress}</span>}
        {extraPair(scope)&&<span>{extraPair(scope)}</span>}
        {showScope&&<button type="button" className="button secondary small" onClick={showScope}>查看组合</button>}
      </>}
    </div>}
  </div>
}

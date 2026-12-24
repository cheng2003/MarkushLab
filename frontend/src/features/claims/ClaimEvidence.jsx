import React, { useState } from 'react'
import { Modal, Mol } from '../../components/WorkbenchUi'

export function siteName(site, siteLabels) {
  return siteLabels?.[String(site)] || `R${site}`
}

export function AuditDetails({ issues }) {
  const grouped = new Map()
  for (const issue of issues) {
    const boundary = issue.lastIndexOf(' · ')
    const reason = boundary < 0 ? issue : issue.slice(boundary+3)
    const locations = grouped.get(reason) || []
    locations.push(boundary < 0 ? '' : issue.slice(0,boundary))
    grouped.set(reason, locations)
  }
  return <details className="draft-review-details">
    <summary>{`成文核对详情（${issues.length} 处）`}</summary>
    <ul>{[...grouped].map(([reason, locations])=><li key={reason}>
      <strong>{reason}{locations.length>1 && `（${locations.length} 处）`}</strong>
      {locations.some(Boolean)&&<ul className="draft-review-locations">
        {locations.map((location,index)=>location&&<li key={index}>{location}</li>)}
      </ul>}
    </li>)}</ul>
  </details>
}

export const checkNames = {inputs:'输入记录', variables:'变量定义', reconstruction:'逐分子还原',
  assignments:'变量分配', fragments:'正文片段', scope:'权利要求覆盖范围', reference:'参考连接位置'}
export const checkStatus = {verified:'程序核验通过', needs_correction:'存在待修正项',
  partial:'范围核算未完成', expanded:'草稿还覆盖了其他结构'}

// The assignment check concerns available mappings. An absent mapping cannot pass a position review.
export function assignmentGaps(result) {
  const rows = result?.validation?.abnormal_rows || []
  const unassigned = Math.max(result?.unassigned_ids?.length || 0, rows.filter(row=>row.status==='unassigned').length)
  const multiple = rows.filter(row=>row.status==='multiple_assignments').length
  const unassessed = rows.filter(row=>['input_issue','rebuild_failed','rebuild_mismatch'].includes(row.status)).length
  return [unassigned && ('未分配 '+unassigned+' 条'), multiple && ('重复分配 '+multiple+' 条'),
    unassessed && ('位置未评估 '+unassessed+' 条')].filter(Boolean).join('，')
}

export function IntegrityReport({report, onLocate}) {
  const [filter,setFilter] = useState('')
  const items = report.fragments.filter(item=>!filter || [item.group,...item.sites,item.term,...item.input_ids]
    .some(text=>text.toLowerCase().includes(filter.toLowerCase())))
  return <div className="integrity-report">
      {report.equivalent_ids.length>0&&<p>{report.equivalent_ids.length} 条存在等价片段映射，已保留候选位置。</p>}
      <input type="search" value={filter} aria-label="筛选变量取值" placeholder="输入变量名、通式、编号或片段"
        onChange={event=>setFilter(event.target.value.trim())}/>
      <div className="integrity-list">{items.map(item=>
        <div key={JSON.stringify([item.group,item.slots,item.term])}>
          <strong>{item.group} · {item.parent&&`${item.parent} → `}{item.sites.join('、')||'未定位'}</strong> <code>{item.term}</code>
          {!item.emitted&&<strong className="integrity-warning"> {item.kind==='unresolved'?'尚未确定取值':'正文未列出'}</strong>}
          <div>{item.input_ids.map(id=><button type="button" key={id} className="text-button" disabled={!onLocate} onClick={()=>onLocate(id)}>
            {id}{item.pending_ids.includes(id)?'（待核对）':''}
          </button>)}</div>
        </div>)}
        {!items.length&&<p>没有符合条件的变量取值。</p>}
      </div>
  </div>
}

// A slice commits independently. Closing this view stops scheduling new slices.
export function FragmentDialog({ fragment, onClose, onRemoveSplit }) {
  const [removing, setRemoving] = useState(false)
  const [error, setError] = useState('')
  const endpoints = fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')
  const subSiteLabel = fragment.sub_parent_variable || siteName(fragment.sub_site, fragment.site_labels)
  const isSubTemplate = fragment.sub_role === 'template'
  const isSubValue = fragment.sub_role === 'value'
  const title = isSubTemplate
    ? `${subSiteLabel} 子位点骨架（${(fragment.sub_variables || []).join('、')}）`
    : isSubValue
      ? `${(fragment.sub_variables || []).join(' / ')} 的取值片段`
      : fragment.label

  async function undoSplit() {
    if (!onRemoveSplit || !fragment.sub_definition_id || removing) return
    setRemoving(true); setError('')
    try {
      await onRemoveSplit({ id: fragment.sub_definition_id, group: fragment.sub_group })
      onClose()
    } catch (err) {
      if (err.name!=='AbortError') setError(err.message || '撤销失败，请重试。')
    } finally {
      setRemoving(false)
    }
  }

  return <Modal title={title} pending={removing&&'正在撤销拆分…'} onClose={()=>{if (!removing) onClose()}}>
    <div className="dialog-form">
      <Mol smiles={fragment.smiles} monochrome substituent alt={fragment.label+'结构'}/>
      {isSubTemplate ? <p className="muted">波浪线端接回 {subSiteLabel}，图中标注的子变量（{(fragment.sub_variables || []).join('、')}）已在下文定义。</p>
        : isSubValue ? <p className="muted">该片段由 {subSiteLabel} 的具体取代基自动拆分得到，波浪线端接回子位点骨架。</p>
        : fragment.linked_value ? <p className="muted">各波浪线端接到哪里，见正文该取值旁的说明。</p>
        : fragment.sites.length>1 ? <p className="muted">图中波浪线端自左至右依次连接 {(fragment.end_order || fragment.sites).map(site=>siteName(site, fragment.site_labels)).join('、')}。</p>
        : <p className="muted">波浪线处接回 {endpoints || '对应变量位'}。</p>}
      <FragmentInputs fragment={fragment}/>
      {error&&<p className="field-error" role="alert">{error}</p>}
      {fragment.sub_manual&&fragment.sub_definition_id&&onRemoveSplit&&<div className="modal-footer">
        <button type="button" className="button secondary" disabled={removing} onClick={undoSplit}>
          {removing?'正在撤销…':'撤销此子 R 位拆分'}
        </button>
      </div>}
    </div>
  </Modal>
}

function FragmentInputs({ fragment }) {
  const ids = fragment.input_ids || []
  return ids.length>0&&<details className="draft-fragment-inputs">
    <summary>对应输入编号（{ids.length}）</summary>
    <small>{ids.join('、')}</small>
  </details>
}

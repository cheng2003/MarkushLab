import React, { useEffect, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { api, issueName } from '../../services/api'
import { Busy, Modal, Mol } from '../../components/WorkbenchUi'
import { useLinkedRSites } from '../substituents/linked/LinkedRSites'
import { atomSiteCount } from './ruleModel'

const linkedRepairIssueCodes = new Set([
  'missing_sites','assignment_not_allowed','chain_domain','mapping_ambiguous','mapping_limit','mapping_unavailable',
])
const linkedRepairStatuses = new Set(['rebuild_failed','rebuild_mismatch'])

export function LinkedCutSuggestionButton({group,issues,assignments,onClick}) {
  const repairable=issues.some(item=>linkedRepairIssueCodes.has(item.code))||
    assignments.some(item=>linkedRepairStatuses.has(item.status))
  const layout=useLinkedRSites(repairable ? group?.core : null)
  if (!repairable||!layout?.sites||layout.error||!Object.keys(layout.sites).length) return null
  return <button type="button" className="button secondary small" onClick={onClick}>查看拆分方式建议</button>
}

// Give each input row one primary reason. Preserve every diagnostic in its detail.
export function groupFindings(rows, repairGroupFor, draft) {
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
      issue?.reason || (failed?.status==='rebuild_mismatch'?'还原结构与原分子不一致':
        failed?'无法按当前取值还原':issueName[first]||first||'漏覆盖'))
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

export function CoreReview({item, parentPath, onEdit, onRestore, onClose}) {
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
      {prior&&<p>这 {rows.length} 条中有 {matched} 条在上个版本还原一致。恢复将把上个版本的全部通式和规则复制为新版本。</p>}
      <div className="modal-footer">
        <button type="button" className="button secondary" onClick={onClose}>关闭</button>
        {prior&&matched>0&&onRestore&&<button type="button" className="button secondary"
          onClick={()=>{onClose();onRestore(prior.revision)}}>恢复上个版本…</button>}
        <button type="button" className="button primary" onClick={()=>{onClose();onEdit(group)}}>编辑当前母核</button>
      </div>
    </div>
  </Modal>
}

export function FindingGroup({item, onLinked, onCore, onRules, renderRow}) {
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

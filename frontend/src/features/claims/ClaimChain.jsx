import React, { useEffect, useState } from 'react'
import { Layers3 } from 'lucide-react'
import { api } from '../../services/api'
import { ActionStatus } from '../../components/WorkbenchUi'
import { ChainClassPreview } from '../substituents/linked/LinkedCutPreview'
import { prepareOnIntent, usePreviewRequest } from '../../services/aiPreview'
import { siteName } from './ClaimEvidence'

function linkedNames(block) {
  return block.linked_sites?.join(block.linked_chain ? '—' : '、') || '相连 R 位'
}

export function LinkedReviewRow({ block, splitPath, onEdit }) {
  const [counts, setCounts] = useState(null)
  const grouped = block.linked_graph || (block.linked_chain && block.linked_sites.length > 2)
  useEffect(()=>{
    if (!grouped || !splitPath) return
    let active = true
    api(splitPath, {method:'POST', body:{group:block.group, summary_only:true}})
      .then(summary=>{if (active) setCounts(summary)})
      .catch(()=>{})
    return ()=>{active = false}
  },[grouped, splitPath, block.group])

  const target = counts?.missing_sites.length
    ? counts.missing_sites.map(site=>siteName(Number(site.slice(1)), block.site_labels)).join('、')
    : linkedNames(block)
  const details = [counts?.choices && `${counts.choices} 条有候选拆分方式`,
    counts?.retainable && `${counts.retainable} 条可一起保留原通式`,
    counts?.manual > (counts?.retainable || 0) && `${counts.manual-(counts.retainable||0)} 条暂无拆分方式`,
    counts?.ready && `${counts.ready} 条有唯一拆分方式`].filter(Boolean)
  return <div className="draft-review-row">
    <div aria-live="polite">
      <strong>{counts?.pending ? `${target} 有 ${counts.pending} 条待处理` : `${target} 的取值待核对`}</strong>
      {details.length>0&&<span>{details.join('，')}</span>}
    </div>
    {onEdit&&<button type="button" className="button primary small" onClick={()=>onEdit(block.group)}>
      {counts?.retainable ? '处理剩余分子' : (block.linked_chain || block.linked_graph) ? '批量处理切分' : '查看取值'}
    </button>}
  </div>
}

function RepairCoverage({preview, onLocate, labels}) {
  const locate = ids=>ids.map(id=><button key={id} type="button" className="text-button"
    onClick={()=>onLocate(id)}>编号 {id}</button>)
  if (!preview.can_apply) return <p role="alert" className="field-error">{preview.reason || '建议未通过整批保存前检查，请调整拆分方式。'}</p>
  const groups=preview.pending_groups || []
  const grouped=new Set(groups.flatMap(row=>row.ids))
  const others=(preview.remaining_ids||[]).filter(id=>!grouped.has(id))
  return <div className="repair-coverage">
    <strong>预计还原一致 {preview.before} → {preview.after} / {preview.total}</strong>
    {!!preview.protected&&<span> · 保留原有 {preview.protected} 条</span>}
    {!preview.scope_complete&&<p>权利要求覆盖范围仍需核对。</p>}
    {!!preview.extra_count&&<p>已发现{!preview.scope_complete&&'至少'} {preview.extra_count} 个额外结构。</p>}
    {preview.reason&&<p>{preview.reason} {locate(preview.withheld_ids||[])}</p>}
    {!!preview.equivalent_ids?.length&&<details>
      <summary>局部对称分支等价 · {preview.equivalent_ids.length} 条</summary>
      <p>同一连接原子上的相同分支可互换，母核位置不变。采用后可查看分配结果记录。</p>
      {locate(preview.equivalent_ids)}
    </details>}
    {!!preview.remaining&&<details open={preview.remaining<=8}>
      <summary>仍待还原 {preview.remaining} 条</summary>
      {groups.map(row=><div key={row.ids[0]}>{locate(row.ids)}
        <span>{row.sites.map(site=>labels[site]||site).join('—')} · {row.reason}</span>
        {!!(row.ring_hydrogen||row.optional_bond)&&<small>
          {[row.ring_hydrogen?'末位取氢 '+row.ring_hydrogen+' 种':'',row.optional_bond?'单键 '+row.optional_bond+' 种':''].filter(Boolean).join('，')}
        </small>}
      </div>)}
      {!!others.length&&<p>{locate(others)}</p>}
      {preview.remaining>(preview.remaining_ids?.length||0)&&<p>另有输入异常，请核对导入记录。</p>}
    </details>}
  </div>
}

export function LinkedChainReport({report, structure, onApply, splitPath, onSaveRepair, onEditLinked, onLocate}) {
  const [skipped,setSkipped]=useState([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [adjustOpen,setAdjustOpen]=useState(false)
  const [instruction,setInstruction]=useState('')
  const [reclassification,setReclassification]=useState('')
  const reclassifying=Boolean(reclassification)
  const runPreview=usePreviewRequest(setReclassification,setError)
  const [customProposal,setCustomProposal]=useState(null)
  const ready=report.status==='ready'
  const applied=report.status==='applied'
  const [checked,setChecked]=useState(null)
  const [retry,setRetry]=useState(0)
  const checkPath=ready&&onApply ? splitPath : null
  useEffect(()=>{
    if (!checkPath) return
    let cancelled=false
    setChecked(null)
    api(checkPath+'/preview-ai',{method:'POST',body:{job_id:report.job_id}})
      .then(result=>{if (!cancelled) setChecked(result)})
      .catch(err=>{if (!cancelled) setChecked({error:err.message})})
    return ()=>{cancelled=true}
  },[checkPath,report.job_id,retry])
  const proposal=customProposal || (checkPath ? checked : null)
  const preview=proposal?.repair_preview
  const activeClasses=proposal?.classes || (checkPath ? [] : report.classes||[])
  const activeAssigned=activeClasses.reduce((sum,item)=>sum+item.ids.length,0)
  const canApply=preview?.can_apply===true && (customProposal ? onSaveRepair : ready && onApply)
  const selected=activeClasses.filter(item=>!skipped.includes(item.ids[0]))
  const count=selected.reduce((sum,item)=>sum+item.ids.length,0)
  const labels=Object.fromEntries(Object.entries(structure?.site_labels||{}).map(([site,label])=>['R'+site,label]))
  async function apply() {
    setBusy(true);setError('')
    try {
      if (customProposal) {
        const selectedIds=selected.flatMap(item=>item.ids)
        const proposed=Object.fromEntries(selectedIds
          .filter(id=>Object.hasOwn(customProposal.assignments||{},id))
          .map(id=>[id,customProposal.assignments[id]]))
        await onSaveRepair(report.group,proposed,Object.keys(proposed))
      } else {
        await onApply(report.job_id,selected.flatMap(item=>item.ids))
      }
    }
    catch (err) { if (err.name!=='AbortError') setError(err.message) }
    finally { setBusy(false) }
  }
  async function reclassify() {
    if (!splitPath || !instruction.trim()) return
    await runPreview('正在按要求重新归类并核对拆分方式…',splitPath,{
      group:report.group, ai_classify:true, instruction:instruction.trim(),
    },result=>{
      if (result.classes?.length || result.repair_preview) {
        setCustomProposal(result)
        setSkipped([])
      } else {
        setError(result.skipped_families
          ? '部分候选超出模型输入上限，未生成通过校验的新归类。可改为手动选拆分方式。'
          : '按当前要求未生成通过结构还原检查的归类，可调整描述或改为手动选拆分方式。')
      }
    })
  }
  const classList=<div className="chain-class-list">{activeClasses.map(item=>{
    const id=item.ids[0]
    const omitted=skipped.includes(id)
    return <ChainClassPreview key={id} item={item} labels={labels} skipped={omitted} action={(ready||customProposal)&&(onApply||onSaveRepair)&&
      <button type="button" className="button secondary small" disabled={busy||reclassifying}
        onClick={()=>setSkipped(previous=>omitted?previous.filter(key=>key!==id):[...previous,id])}>
        {omitted?'纳入本次确认':'暂不采用此类'}
      </button>}/>
  })}</div>
  const showAdjustTrigger=Boolean((!applied||customProposal)&&(splitPath||onEditLinked))
  return <section className="chain-review-card" aria-label="AI 归类结果">
    {(busy||reclassifying)&&<ActionStatus floating>{busy?'正在保存分配结果并重新核算…':reclassification.message}</ActionStatus>}
    <div className="chain-review-card-head">
      <div className="chain-review-title">
        <span className="chain-review-icon"><Layers3 size={18} aria-hidden="true"/></span>
        <div>
          <h4>{customProposal?'按要求调整的建议':ready?'AI 归类建议':applied?'已采用的归类结果':'AI 归类结果'}</h4>
          {checkPath&&!proposal&&<p role="status">正在本地核对原子位置和权利要求覆盖范围…</p>}
          {!ready&&!applied&&!customProposal&&<p>本次没有生成可采用的类别。</p>}
          {!!(customProposal?customProposal.skipped_families:report.skipped_families)&&<p>
            {customProposal?customProposal.skipped_families:report.skipped_families} 个候选类别超出模型输入上限，未参与本次归类。
          </p>}
        </div>
      </div>
      {!!activeAssigned&&<span className="chain-review-count">
        <strong>{activeAssigned}</strong> 条{activeClasses.length>0&&<> · {activeClasses.length} 类</>}
      </span>}
    </div>
    {proposal?.error&&<p role="alert" className="field-error">{proposal.error}
      <button type="button" className="text-button" onClick={()=>setRetry(n=>n+1)}>重新检查</button></p>}
    {preview&&(!skipped.length||!preview.can_apply
      ? <RepairCoverage preview={preview} onLocate={onLocate} labels={labels}/>
      : <p>选择已变更，保存前将重新核对所选编号及整批范围。</p>)}
    {applied&&!!report.deferred_classes?.length&&<details className="chain-applied-details">
      <summary>保留原取值 · {Object.keys(report.deferred_assignments||{}).length} 条</summary>
      {report.deferred_classes.map(item=><ChainClassPreview key={item.ids[0]} item={item} labels={labels} skipped/>)}
    </details>}
    {activeClasses.length>0&&((applied&&!customProposal)||activeClasses.length>3
      ? <details className="chain-applied-details"><summary>查看类别和代表结构{skipped.length?' · 已排除 '+skipped.length+' 类':''}</summary>{classList}</details>
      : classList)}
    {((ready&&onApply)||customProposal||showAdjustTrigger||(applied&&onEditLinked))&&<div className="chain-review-actions">
      <div className="chain-review-actions-left">
        {showAdjustTrigger&&<button type="button" className="text-button" disabled={busy||reclassifying}
          onClick={()=>setAdjustOpen(open=>!open)}>
          {adjustOpen?'收起调整':'分法不合适？调整分法'}
        </button>}
        {customProposal&&<button type="button" className="text-button" disabled={busy||reclassifying}
          onClick={()=>{setCustomProposal(null);setSkipped([]);setError('')}}>
          返回默认建议
        </button>}
        {applied&&!customProposal&&onEditLinked&&<button type="button" className="text-button" disabled={busy}
          onClick={()=>onEditLinked(report.group)}>
          重新调整拆分方式
        </button>}
      </div>
      {(ready||customProposal)&&(onApply||onSaveRepair)&&<button type="button" className="button primary small"
        disabled={busy||reclassifying||!count||!canApply} onClick={apply}>
        {busy?'正在保存…':canApply?'采用 '+count+' 条并重算':'采用建议并重算'}
      </button>}
    </div>}
    {adjustOpen&&<div className="chain-adjust-panel" role="region" aria-label="调整 AI 归类分法">
      {splitPath&&onSaveRepair&&<div className="chain-adjust-row" {...prepareOnIntent('standard',!busy&&!reclassifying)}>
        <input type="text" aria-label="串联变量分配要求" value={instruction} maxLength={300}
          disabled={busy||reclassifying}
          placeholder="写一句你的分法，如：靠近母核的苯环留在 R1，连接基归 R2"
          onChange={event=>setInstruction(event.target.value)}
          onKeyDown={event=>{if (event.key==='Enter'&&instruction.trim()&&!busy&&!reclassifying) {event.preventDefault();reclassify()}}}/>
        <button type="button" className="button secondary small"
          disabled={busy||reclassifying||!instruction.trim()} onClick={reclassify}>
          {reclassifying?'正在重新归类…':'按要求重新归类'}
        </button>
      </div>}
      {onEditLinked&&<div className="chain-adjust-manual">
        <span className="muted">也可以完全不用 AI，自己挑 1 个代表分子的切口并批量套用到同类分子：</span>
        <button type="button" className="button secondary small" disabled={busy||reclassifying}
          onClick={()=>onEditLinked(report.group)}>
          不用 AI，手动选拆分方式
        </button>
      </div>}
    </div>}
    {error&&<p role="alert" className="field-error">{error}</p>}
  </section>
}

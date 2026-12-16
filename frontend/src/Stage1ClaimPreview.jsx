import React, { useEffect, useImperativeHandle, useRef, useState } from 'react'
import { ChevronDown, Download, FileText, Layers3, ZoomIn } from 'lucide-react'
import { api, structureUrl } from './api'
import { ActionStatus, Modal, Mol, formatPatentText } from './common'
import { ChainClassPreview } from './LinkedRChoices'
import { prepareOnIntent, usePreviewRequest } from './aiPreview'

import CombinationMatrix, {matrixData} from './CombinationMatrix'
import './Stage1Review.css'

function siteName(site, siteLabels) {
  return siteLabels?.[String(site)] || `R${site}`
}

function linkedNames(block) {
  return block.linked_sites?.join(block.linked_chain ? '—' : '、') || '相连 R 位'
}

function LinkedReviewRow({ block, splitPath, onEdit }) {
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
  const details = [counts?.choices && `${counts.choices} 条有候选切法`,
    counts?.retainable && `${counts.retainable} 条可一起保留原通式`,
    counts?.manual > (counts?.retainable || 0) && `${counts.manual-(counts.retainable||0)} 条暂无切法`,
    counts?.ready && `${counts.ready} 条有唯一切法`].filter(Boolean)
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

function AuditDetails({ issues }) {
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

const checkNames = {inputs:'输入记录', variables:'变量定义', reconstruction:'逐分子还原',
  assignments:'变量归属', fragments:'正文片段', scope:'成文范围', reference:'参考连接位置'}
const checkStatus = {verified:'程序核验通过', needs_correction:'存在待修正项',
  partial:'范围核算未完成', expanded:'成文范围有扩展'}

// The assignment check concerns available mappings. An absent mapping cannot pass a position review.
function assignmentGaps(result) {
  const rows = result?.validation?.abnormal_rows || []
  const unassigned = Math.max(result?.unassigned_ids?.length || 0, rows.filter(row=>row.status==='unassigned').length)
  const multiple = rows.filter(row=>row.status==='multiple_assignments').length
  const unassessed = rows.filter(row=>['input_issue','rebuild_failed','rebuild_mismatch'].includes(row.status)).length
  return [unassigned && ('未分配 '+unassigned+' 条'), multiple && ('重复分配 '+multiple+' 条'),
    unassessed && ('位置未评估 '+unassessed+' 条')].filter(Boolean).join('，')
}

export function AssessmentComparison({assessment,reviewedAt}) {
  const {reassessed,original,current,reviewed}=assessment
  if (!reassessed) return null
  const priorReview=reviewed && reviewed.result_digest!==original.result_digest && reviewed.result_digest!==current.result_digest
  const entries=[['原始核验',original],['当前复评',current]]
  if (priorReview) entries.push(['审核时核验',reviewed])
  return <section className="panel assessment-comparison" aria-label="核验结果对照">
    <div className="panel-head"><div>
      <h2>核验结果对照</h2>
      <p>下方草稿与统计采用当前复评结果。原始核验记录已保留。</p>
    </div></div>
    <div className="panel-padding">
      {entries.map(([label,summary])=><div key={label}>
        <strong>{label}</strong>
        {reviewed?.result_digest && reviewed.result_digest===summary.result_digest && <span className="chip">审核依据</span>}
        <p>{checkStatus[summary.status]||'未记录核验结论'} · 回拼一致 {summary.verified??'—'} 条</p>
        <p>成文范围{summary.scope_complete==null?'未记录':summary.scope_complete?'已核算完毕':'尚未核完'}</p>
        <small>核验版本 {summary.version??'未记录'} · 成文版本 {summary.render_version??'未记录'}</small>
      </div>)}
    </div>
    {reviewedAt&&!reviewed&&<p className="alert warn">历史审核未绑定具体核验结果，无法确认当时采用的核验依据。</p>}
  </section>
}

function IntegrityReport({report, onLocate}) {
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
function useScopeContinuation(path, digest, refresh) {
  const current = useRef(null)
  const [running,setRunning] = useState(false)
  const [pausing,setPausing] = useState(false)
  const [message,setMessage] = useState('')
  const [error,setError] = useState('')
  useEffect(()=>{
    setRunning(false)
    setPausing(false)
    return ()=>{ current.current=null }
  },[path])
  async function start() {
    if (!path || !digest || current.current) return
    const task = {paused:false}
    current.current=task
    setRunning(true)
    setMessage('')
    setError('')
    let expected=digest
    try {
      do {
        const step=await api(path,{method:'POST',body:{expected_result_digest:expected}})
        if (task!==current.current) return
        expected=step.result_digest
        setMessage('已核对 '+step.checked+' 组取值，发现'+(step.complete?'':'至少 ')+step.extras+' 个额外结构。')
        if (!step.resumable) break
      } while (!task.paused)
    } catch (error) {
      if (task===current.current) setError(error.message)
    } finally {
      if (task===current.current) {
        try { await refresh() }
        catch { setError('无法刷新本稿，请重新打开查看已保存的核算进度。') }
        if (task===current.current) {
          current.current=null
          setRunning(false)
          setPausing(false)
        }
      }
    }
  }
  function pause() {
    if (current.current) current.current.paused=true
    setPausing(true)
  }
  return {running,pausing,pause,start,message,error}
}

function DraftScope({scope, inputCount, records, expanded=false, children}) {
  const distinct=records?.length && records.every(row=>row.key && !row.problems?.length)
    ? new Set(records.map(row=>row.key)).size : null
  const [zoom,setZoom]=useState(null)
  const pending = scope.missing_ids.length || scope.unverified_ids.length
  const checks = scope.claim_checks || []
  const showChecks = checks.length>1 || checks.some(item=>!item.complete || item.extra_count>0 ||
    item.matched_count!==item.expected_count || item.review?.length)
  return <details className="inline-details scope-details" open={expanded} aria-label="成文范围核对">
    <summary>成文覆盖 {scope.covered_ids.length} / {inputCount}
      {scope.extra_examples.length>0&&' · 可生成已列组合之外的结构'}
    </summary>
    {distinct!=null&&distinct<inputCount&&<p>{inputCount} 个输入编号，按规范化结构去重后为 {distinct} 种。</p>}
    {showChecks&&<div role="group" aria-label="逐项成文范围">
      {checks.map(item=><p key={item.claim_id}>
        <strong>权利要求 {item.number}</strong>
        {!item.complete&&<strong> · 核算未完成</strong>}
        {' · 命中 '}{item.matched_count} / {item.expected_count} 个结构
        {item.checked_combinations!=null&&<> · 已核对 {item.checked_combinations}
          {item.candidate_combinations!=null&&<> / {item.candidate_combinations}</>} 组取值</>}
        {item.extra_count>0&&<strong> · 已发现{!item.complete&&'至少'} {item.extra_count} 个额外结构</strong>}
        {!!item.limited_groups?.length&&' · 已限定组合'}
        {!!item.conditional_groups?.length&&' · 已注明适用条件'}
        {item.review?.map(reason=><span key={reason}> · {reason}</span>)}
        {item.stop_notes?.map(reason=><span key={reason}> · {reason}</span>)}
      </p>)}
      {checks.some(item=>item.checked_combinations!=null)&&
        <p className="muted">取值按连接位统计，包含可能受化学条件限制的搭配。</p>}
    </div>}
    {children}
    {!!pending&&<p className="scope-ids">
      {scope.complete?'未命中编号':'待核对编号'} {([...scope.missing_ids,...scope.unverified_ids]).join('、')}
    </p>}
    {!showChecks&&!!scope.limited_groups?.length&&<p>已按正文列出的关联条件核对允许组合。</p>}
    {scope.child_combinations>0&&<p>另核对了 {scope.child_combinations} 组子变量独立搭配。</p>}
    {scope.input_issue_count>0&&<p>{scope.input_issue_count} 条输入待确认。</p>}
    {scope.review?.map(reason=><p key={reason}>{reason}</p>)}
    {scope.work_limited&&!checks.some(item=>item.stop_notes?.length)&&<p>已达到组合核算上限。</p>}
    {!!scope.extra_examples.length&&<>
      <p>以下结构可由正文列出的变量取值组合生成。若需要保留特定搭配，请复核关联条件。</p>
      <div className="scope-examples">{scope.extra_examples.map((example,i)=>
        <button className="fragment-zoom" key={example.smiles} type="button" aria-haspopup="dialog"
          aria-label={`放大额外结构 ${i+1}`} onClick={()=>setZoom(example)}>
          <Mol compact monochrome smiles={example.smiles} alt="已列组合之外的结构示例"/>
          <ZoomIn size={16}/>
        </button>)}
      </div>
      {zoom&&<Modal title="额外结构示例" wide onClose={()=>setZoom(null)}>
        <div className="scheme-original"><Mol monochrome smiles={zoom.smiles} alt="额外结构放大图"/>
          <code className="smiles">{zoom.smiles}</code>
        </div>
      </Modal>}
    </>}
    {scope.examples_limited&&<p>这里只展示 {scope.extra_examples.length} 个额外结构示例。</p>}
  </details>
}

function LimitPreview({path, enable, before, total, busy, onSave, onClose}) {
  const [result,setResult]=useState(null)
  const [error,setError]=useState('')
  const [saveError,setSaveError]=useState('')
  const [attempt,setAttempt]=useState(0)
  useEffect(()=>{
    let active=true
    api(path+'?enable='+enable)
      .then(value=>{if (active) setResult(value)})
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,enable,attempt])
  const scope=result?.draft_scope
  const possible=scope && (!enable || scope.limited_groups.length>0)
  return <Modal title={enable?'关联限定预览':'取消关联限定'} pending={busy&&'正在更新关联限定…'} onClose={()=>{if (!busy) onClose()}}>
    <div className="dialog-form">
      {error?<p role="alert" className="field-error">{error}</p>:!scope?<p role="status">正在试算成文范围…</p>:<>
        <strong>成文覆盖 {before.covered_ids.length} → {scope.covered_ids.length} / {total}</strong>
        <p>{enable?'按已列组合约束变量搭配，可能收窄成文范围。':'取消可选的关联限定后，可能产生额外结构。从属项中明确指定的配对和化学适用条件仍会保留。'}</p>
        {result.risks?.map(risk=><p key={risk} className="alert warn">{risk}</p>)}
        <DraftScope scope={scope} inputCount={total}/>
        {result.status!=='verified'&&<p role="status">{checkStatus[result.status]||'仍需核对'}，保存后仍为待核对稿。</p>}
        {result.issues.length>0&&<AuditDetails issues={result.issues}/>}
        {!!result.paragraphs.length&&<div className="limit-paragraphs">{result.paragraphs.map((line,index)=>
          <p key={index}>{index===0||line.group!==result.paragraphs[index-1].group?<strong>{line.group} · </strong>:null}
            {formatPatentText(line.text,'limit-'+index)}</p>)}</div>}
        {!possible?<p role="alert">未能生成可核对的限定，请核对变量和片段。</p>:
          saveError||!result.preview_id?<p role="alert" className="field-error">{saveError||'缺少预检凭据，请重新试算。'}</p>:
          <button className="button primary" type="button" disabled={busy} onClick={async()=>{
            try { await onSave(enable,result.preview_id);onClose() }
            catch (err) { setSaveError(err.message) }
          }}>{busy?'正在保存…':enable?'写入限定并生成新版本':'取消限定并生成新版本'}</button>}
      </>}
      {(error||saveError||(possible&&!result.preview_id))&&<button type="button" className="button secondary" disabled={busy}
        onClick={()=>{setError('');setSaveError('');setResult(null);setAttempt(n=>n+1)}}>重新试算</button>}
    </div>
  </Modal>
}

function RepairCoverage({preview, onLocate, labels}) {
  const locate = ids=>ids.map(id=><button key={id} type="button" className="text-button"
    onClick={()=>onLocate(id)}>编号 {id}</button>)
  if (!preview.can_apply) return <p role="alert" className="field-error">{preview.reason || '建议未通过整批预检，请调整切法。'}</p>
  const groups=preview.pending_groups || []
  const grouped=new Set(groups.flatMap(row=>row.ids))
  const others=(preview.remaining_ids||[]).filter(id=>!grouped.has(id))
  return <div className="repair-coverage">
    <strong>预计回拼一致 {preview.before} → {preview.after} / {preview.total}</strong>
    {!!preview.protected&&<span> · 保留原有 {preview.protected} 条</span>}
    {!preview.scope_complete&&<p>成文范围仍需核对。</p>}
    {!!preview.extra_count&&<p>已发现{!preview.scope_complete&&'至少'} {preview.extra_count} 个额外结构。</p>}
    {preview.reason&&<p>{preview.reason} {locate(preview.withheld_ids||[])}</p>}
    {!!preview.equivalent_ids?.length&&<details>
      <summary>局部对称分支等价 · {preview.equivalent_ids.length} 条</summary>
      <p>同一连接原子上的相同分支可互换，母核位置不变。采用后可查看归属记录。</p>
      {locate(preview.equivalent_ids)}
    </details>}
    {!!preview.remaining&&<details open={preview.remaining<=8}>
      <summary>仍待回拼 {preview.remaining} 条</summary>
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

function LinkedChainReport({report, structure, onApply, splitPath, onSaveRepair, onEditLinked, onLocate}) {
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
    await runPreview('正在按要求重新归类并核对切法…',splitPath,{
      group:report.group, ai_classify:true, instruction:instruction.trim(),
    },result=>{
      if (result.classes?.length || result.repair_preview) {
        setCustomProposal(result)
        setSkipped([])
      } else {
        setError(result.skipped_families
          ? '部分候选超出模型输入上限，未生成通过校验的新归类。可改为手动选切法。'
          : '按当前要求未生成通过回拼校验的归类，可调整描述或改为手动选切法。')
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
    {(busy||reclassifying)&&<ActionStatus floating>{busy?'正在保存归属并重新核算…':reclassification.message}</ActionStatus>}
    <div className="chain-review-card-head">
      <div className="chain-review-title">
        <span className="chain-review-icon"><Layers3 size={18} aria-hidden="true"/></span>
        <div>
          <h4>{customProposal?'按要求调整的建议':ready?'AI 归类建议':applied?'已采用的归类结果':'AI 归类结果'}</h4>
          {checkPath&&!proposal&&<p role="status">正在本地核对原子归属和成文范围…</p>}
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
      <button type="button" className="text-button" onClick={()=>setRetry(n=>n+1)}>重新预检</button></p>}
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
          重新调整切法
        </button>}
      </div>
      {(ready||customProposal)&&(onApply||onSaveRepair)&&<button type="button" className="button primary small"
        disabled={busy||reclassifying||!count||!canApply} onClick={apply}>
        {busy?'正在保存…':canApply?'采用 '+count+' 条并重算':'采用建议并重算'}
      </button>}
    </div>}
    {adjustOpen&&<div className="chain-adjust-panel" role="region" aria-label="调整 AI 归类分法">
      {splitPath&&onSaveRepair&&<div className="chain-adjust-row" {...prepareOnIntent('standard',!busy&&!reclassifying)}>
        <input type="text" aria-label="串联变量归属要求" value={instruction} maxLength={300}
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
          不用 AI，手动选切法
        </button>
      </div>}
    </div>}
    {error&&<p role="alert" className="field-error">{error}</p>}
  </section>
}

function FragmentDialog({ fragment, onClose, onRemoveSplit }) {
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

export default function Stage1ClaimPreview({ draft, version, outcome, source, selectedGroup, onSelectGroup, onLocate, navigationRef,
                                             onEditFigure, onEditLinked, linkedSplitPath, onRemoveSplit, wordPath, schemeLabel,
                                             comparing, totalCheck, alignment, chainAiJob, chainReport, onApplyChain,
                                             onSaveChainRepair, onToggleLimits, limitsPath, limitsBusy: editing, limitsEnabled,
                                             continuationPath, onScopeRefresh, issueCount = 0, coreGroups = [], onReviewCore }) {
  const [fragment, setFragment] = useState(null)
  const [removingSplitId, setRemovingSplitId] = useState(null)
  const [removeError, setRemoveError] = useState('')
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const [receipt, setReceipt] = useState('')
  const exportRequest = useRef(null)
  const documentHead = useRef(null)
  const inspector = useRef(null)
  const [limitChange,setLimitChange]=useState(null)
  const assigning = ['queued','running'].includes(chainAiJob?.status)
  const progress = useScopeContinuation(continuationPath,version.stage1_assessment?.current?.result_digest,onScopeRefresh)
  const limitsBusy = editing || progress.running
  const wordReady = Boolean(wordPath && version.job.status === 'done'&&!assigning&&!progress.running)
  const positionReview = (totalCheck || alignment) && (alignment?.status !== 'consistent' ||
    Boolean(alignment?.review_ids?.length || alignment?.unassessed_ids?.length))
  const verified = totalCheck?.verified ?? outcome?.verified_ids?.length
  const validation = (totalCheck || outcome)?.validation
  const scope = (totalCheck || outcome)?.draft_scope
  const assignmentGap = assignmentGaps(totalCheck || outcome)
  const groups=version.revision.data.groups || []
  const matrix=!totalCheck && groups.length===1 && matrixData(
    [{...groups[0],site_labels:draft.structures[groups[0].name]?.site_labels}],source?.records,scope)
  const figures = new Map(draft.fragments.map(item=>[item.label,item]))
  const fixed = [...new Map(draft.body.flatMap(block=>block.figures || []).map(item=>[item.group,item])).values()]
  const subDefinitions = draft.sub_definitions || []
  const reviewingChain=chainReport?.status==='ready'&&!!onApplyChain
  const pendingLinked = [...new Map(draft.body.filter(block=>block.kind==='formula' && block.linked_r_pending &&
    !(reviewingChain&&block.group===chainReport.group))
    .map(block=>[block.group,block])).values()]
  const auditIssues = draft.text_audit?.issues || []
  const [panel,setPanel] = useState(null)
  function showInspector(key) {
    setPanel(key)
    requestAnimationFrame(()=>{
      const target = inspector.current
      if (!target) return
      const detail = target.querySelector('details.scope-details')
      if (detail) detail.open = true
      target.scrollIntoView({block:'start'})
    })
  }
  useImperativeHandle(navigationRef,()=>({
    showDocument() { documentHead.current?.scrollIntoView({block:'start'}) },
    showScope() { if (scope) showInspector('scope') },
    showChecks() { showInspector('checks') },
  }),[scope])
  const [showAllActions,setShowAllActions] = useState(false)
  const count = source?.records.length ?? '—'
  const coverageText = verified!=null ? `回拼一致 ${verified} / ${count}` : ''
  const verifiedIds = (totalCheck || outcome)?.verified_ids
  const covered = scope && new Set(scope.covered_ids)
  const different = scope && verified!=null && (verified!==scope.covered_ids.length ||
    verifiedIds?.some(id=>!covered.has(id)))
  const expanded = Boolean(scope?.extra_count || scope?.extra_examples.length)
  const partial = scope && (!scope.complete || scope.work_limited)
  const scopeSignals = [
    different && (partial?'已核对编号有差异':'回拼与成文覆盖不一致'),
    partial && '未算完', expanded && '有额外结构',
    limitsEnabled && '已限定组合',
  ].filter(Boolean)
  const allClean = validation?.status==='verified' && Object.values(validation.checks).every(Boolean) &&
    !issueCount && !assignmentGap && !positionReview && !auditIssues.length && !pendingLinked.length &&
    !validation.issues?.length && draft.text_audit?.ok && scope?.complete && !partial && !different && !expanded
  const reviewSignals = [
    positionReview && '连接位置待核对',
    auditIssues.length>0 && `正文 ${auditIssues.length} 处`,
    assignmentGap,
    chainAiJob?.status==='failed' && '自动归属未完成',
    !totalCheck && outcome?.scope==='open' && '部分核算',
    !totalCheck && !!outcome?.extras?.length && `额外覆盖 ${outcome.extras.length} 条`,
  ].filter(Boolean)
  function panelButton(key, label, tone='', detail='') {
    return <button type="button" className={'review-toggle '+tone} aria-expanded={panel===key}
      aria-label={detail?label+' · '+detail:undefined}
      onClick={()=>setPanel(panel===key?null:key)}>
      {label}<ChevronDown size={14} aria-hidden="true"/>
    </button>
  }
  const wordUrl = new URL('/api'+wordPath, window.location.origin)
  // Only the saved revision itself can use its review. Derived previews have separate URLs.
  const reviewedDigest = version.stage1_assessment?.reviewed?.result_digest
  const confirmedWord = !totalCheck && !version.automatic_grouping &&
    wordPath?.endsWith('/revisions/'+version.revision.id+'/word') && version.revision.reviewed_at &&
    reviewedDigest && reviewedDigest===version.stage1_assessment?.current?.result_digest &&
    allClean && scope?.complete && draft.text_audit?.ok
  wordUrl.searchParams.set('chemdraw', 'true')
  wordUrl.searchParams.set('image_fallback', 'true')

  useEffect(()=>{
    setExportError('')
    setReceipt('')
    setExporting(false)
    return ()=>{
      exportRequest.current?.abort()
      exportRequest.current=null
    }
  },[wordPath,confirmedWord,version.stage1_assessment?.current?.result_digest])

  async function exportSchemeWord(event) {
    event.preventDefault()
    if (!wordReady || exportRequest.current) return
    const controller = new AbortController()
    exportRequest.current = controller
    setExporting(true)
    setExportError('')
    setReceipt('')
    try {
      const response = await fetch(wordUrl, {signal:controller.signal})
      if (!response.ok) {
        const error = await response.json().catch(()=>({}))
        throw new Error(error.detail || 'Word 导出失败，请稍后重试。')
      }
      const blob = await response.blob()
      if (controller.signal.aborted) return
      if (!blob.size || blob.type.startsWith('text/')) throw new Error('未收到有效的 Word 文件，请重试。')
      const file = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = file
      link.download = response.headers.get('Content-Disposition')?.match(/filename=([\w.-]+\.docx)/i)?.[1] || 'markush.docx'
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(()=>URL.revokeObjectURL(file), 1000)
      const format = response.headers.get('X-Markush-Word-Format')
      const label = format==='chemdraw' ? '已导出含 ChemDraw 对象的 Word' :
        format==='images' ? '已导出图片版 Word' : '已导出 Word，结构格式未返回'
      setReceipt(label+' · '+(confirmedWord?'已确认稿':'待核对稿'))
    } catch (error) { if (!controller.signal.aborted) setExportError(error.message) }
    finally {
      if (controller===exportRequest.current) {
        exportRequest.current = null
        setExporting(false)
      }
    }
  }

  function editFigure(item, isFragment = false, location = undefined, initialMode = 'replace') {
    if (onEditFigure && !location?.read_only) onEditFigure(item, isFragment, location, initialMode)
    else if (isFragment) setFragment(item)
  }

  async function removeSplit(split) {
    if (!onRemoveSplit || removingSplitId) return
    setRemovingSplitId(split.id);setRemoveError('')
    try { await onRemoveSplit(split) }
    catch (err) { if (err.name!=='AbortError') setRemoveError(err.message) }
    finally { setRemovingSplitId(null) }
  }

  function renderTextSegment(text, textFragments, location, keyPrefix) {
    const keys = textFragments ? Object.keys(textFragments) : []
    if (!keys.length || !text) return formatPatentText(text, keyPrefix)
    const escaped = [...keys].sort((a, b) => b.length - a.length).map(item => item.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    const pattern = new RegExp(`(?<=选自|为|、|或|（|，)(${escaped.join('|')})(?=、|或|。|，|）|；|$)`, 'g')
    const nodes = []
    let cursor = 0
    for (const match of text.matchAll(pattern)) {
      const start = match.index
      const name = match[1]
      if (start > cursor) {
        nodes.push(<React.Fragment key={`${keyPrefix}-t-${cursor}`}>{formatPatentText(text.slice(cursor, start), `${keyPrefix}-t-${cursor}`)}</React.Fragment>)
      }
      const frag = textFragments[name]
      nodes.push(<button type="button" className="draft-text-fragment" key={`${keyPrefix}-${start}`}
        data-text-fragment={name}
        title={(onEditFigure ? '点击编辑 ' : '点击查看 ') + name}
        onClick={() => editFigure(frag, true, location)}>{formatPatentText(name, `${keyPrefix}-f-${start}`)}</button>)
      cursor = start + name.length
    }
    if (!nodes.length) return formatPatentText(text, keyPrefix)
    if (cursor < text.length) {
      nodes.push(<React.Fragment key={`${keyPrefix}-t-${cursor}`}>{formatPatentText(text.slice(cursor), `${keyPrefix}-t-${cursor}`)}</React.Fragment>)
    }
    return nodes
  }

  function definition(block) {
    const location = block.fragment_edit
    if (!block.display_parts) return renderTextSegment(block.text, block.text_fragments, location, 'plain')
    return block.display_parts.map((part, index)=>'text' in part
      ? <React.Fragment key={index}>{renderTextSegment(part.text, block.text_fragments, location, `part-${index}`)}</React.Fragment>
      : <span className={'draft-structure-options'+(part.multiline?' multiline':'')} key={index}>
        {part.structures.map(({label,separator}, option)=>{
          const fragment = {...figures.get(label), ...block.fragment_sources?.[label]}
          const description = location?.split_id
            ? location.template_label === label
              ? `${location.site_label} 子位点骨架结构式`
              : `${location.variables.join('、')} 的取值结构式`
            : location?.linked_site
              ? `${location.site_label} 相连变量的取值结构式`
              : fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')+'的片段结构式'
          const nestedValue = location?.split_id && label !== location.template_label
          const canSplit = Boolean(onEditFigure && !location?.read_only &&
            ((!location?.linked_site && !location?.split_id) || nestedValue) &&
            fragment.sites?.length === 1)
          return <span className={'draft-structure-option' + (canSplit ? ' splittable' : '')} key={option}>
            <span className="draft-structure-wrap">
              <button type="button" className="draft-structure-button" data-fragment={label} data-size={fragment.size}
                aria-label={(onEditFigure?'编辑':'查看')+description} onClick={()=>editFigure(fragment,true,location)}>
                <img src={structureUrl(fragment.smiles, null, true, 0, true)} alt={description} loading="lazy"/>
              </button>
              {canSplit && <button type="button" className="draft-structure-split-btn"
                title={nestedValue ? '继续嵌套拆分为下一级子 R 位' : '将此取代基拆分为子 R 位并批量归类同组片段'}
                onClick={()=>editFigure(fragment, true, location, 'split')}>
                {nestedValue ? '嵌套再拆' : '拆子位点'}
              </button>}
            </span>
            {separator&&<span>{separator}</span>}
          </span>
        })}
      </span>)
  }

  return <section className="draft-preview draft-document" aria-label="基础权利要求草稿">
    <div className="draft-document-head" ref={documentHead}>
      <div className="draft-heading">
        <h3><FileText size={18}/>{comparing&&schemeLabel?schemeLabel+' · 基础权利要求草稿':'基础马库什权利要求草稿'}</h3>
        {!!reviewSignals.length&&<p>{reviewSignals.join(' · ')}</p>}
      </div>
      <div className="draft-tools">
        {(validation||auditIssues.length>0||reviewSignals.length>0)&&panelButton('checks',
          allClean?'程序核验通过':reviewSignals.length||validation?.status==='expanded'?'核验详情':'核验待处理',
          allClean?'passed':'attention',reviewSignals.join(' · '))}
        {scope&&panelButton('scope',scopeSignals.length?`成文范围 · ${scopeSignals.join(' · ')}`:'成文范围',
          (partial||different||expanded)?'attention':'')}
        {validation&&panelButton('trace','片段溯源')}
      </div>
      {wordReady&&<div className="title-actions"><a className="button secondary small" href={wordUrl.pathname+wordUrl.search}
        aria-disabled={exporting||undefined} onClick={exportSchemeWord}>
        <Download size={16}/>{exporting?'正在导出…':confirmedWord?'导出已确认稿 Word':'导出待核对稿 Word'}
      </a></div>}
    </div>
    {exporting&&<ActionStatus floating>正在生成 Word 文档…</ActionStatus>}
    {exportError&&<p className="field-error" role="alert">{exportError}</p>}
    {receipt&&<p className="word-receipt" role="status">{receipt}</p>}
    {panel==='checks'&&<section ref={inspector} className="draft-inspector" aria-label="核验详情">
      <div className="draft-check-counts">
        <strong>{coverageText}</strong>
        {scope&&<strong>成文覆盖 {scope.covered_ids.length} / {count}</strong>}
        {different&&verified===scope.covered_ids.length&&<span>数量相同，命中的编号不同。</span>}
      </div>
      <div className="chips">{Object.entries(validation?.checks||{}).map(([key,ok])=>{
        const gap = key==='assignments' ? assignmentGap : key==='reference' && alignment?.unassessed_ids?.length ?
          '未评估 '+alignment.unassessed_ids.length+' 条' : ''
        return <span key={key} className={'chip'+(ok&&!gap?'':' warn')}>
          {checkNames[key]||key} · {gap ? (ok ? gap : '待核对，'+gap) : ok?'通过':'待核对'}
        </span>
      })}</div>
      <p className="muted">{confirmedWord?'本次核验已由人工确认。':version.revision.reviewed_at&&!totalCheck&&!version.automatic_grouping?
        '此版有复核记录，仍请核对差异或复核依据。':'此稿尚未人工确认。'}切分位置和保护范围由专利人员判断。</p>
      {positionReview&&<p className="muted">通式连接位置待核对，请核对上方通式与原图的连接位点。</p>}
      {chainAiJob?.status==='failed'&&<p className="field-error">本次自动归属未完成，请查看待处理分组。</p>}
      {auditIssues.length>0&&<AuditDetails issues={auditIssues}/>}
      <p className="muted">{onEditFigure?'点击片段图可修改结构，悬停可拆子位点。':'点击片段图可查看结构及对应编号。'}</p>
    </section>}
    {panel==='trace'&&validation&&<section className="draft-inspector" aria-label="片段溯源">
      <IntegrityReport report={validation} onLocate={onLocate&&((id,line,atoms)=>onLocate(id,line,atoms,'片段溯源'))}/>
    </section>}
    {panel==='scope'&&scope&&<section ref={inspector} className="draft-inspector" aria-label="成文范围">
      {different&&<strong>{coverageText}</strong>}
      {scope.continuation&&<p>本稿已保存 {scope.continuation.proofs} 条核验记录，含子变量和化学排除记录。</p>}
      {continuationPath&&<div className="scope-continuation">
        <p>可分段核对剩余组合，进度自动保存。续算不会改变取值或收窄正文。</p>
        <button type="button" className="button secondary small"
          disabled={progress.running?progress.pausing:editing||exporting}
          onClick={progress.running?progress.pause:progress.start}>
          {progress.running?(progress.pausing?'本段结束后暂停':'暂停核算'):'继续核算成文范围'}
        </button>
        {progress.running&&<span role="status"> 正在核算… {progress.message}</span>}
      </div>}
      {progress.error&&<p role="alert" className="field-error">{progress.error}</p>}
      <DraftScope scope={scope} inputCount={count} records={source?.records} expanded>
        {matrix&&<CombinationMatrix data={matrix} {...{scope,limitsEnabled,limitsBusy}}
          onLocate={onLocate&&((id,line,atoms)=>onLocate(id,line,atoms,'组合'))}
          onToggleLimits={onToggleLimits ? setLimitChange : undefined}/>}
        {onToggleLimits&&(limitsEnabled||(!matrix?.canLimit&&expanded))&&
          <button type="button" className="button secondary small" disabled={limitsBusy}
            onClick={()=>setLimitChange(!limitsEnabled)}>
            {limitsEnabled?'取消关联限定':'预览按已列组合收窄范围'}
          </button>}
      </DraftScope>
    </section>}
    {!assigning&&(coreGroups.length>0||pendingLinked.length>0)&&(()=>{
      const batchItems=[
        ...coreGroups.map(item=>({kind:'core',key:'core:'+item.key,item})),
        ...pendingLinked.map(block=>({kind:'linked',key:'linked:'+block.group,block})),
      ]
      const limit=2
      const visible=showAllActions?batchItems:batchItems.slice(0,limit)
      const hiddenCount=batchItems.length-visible.length
      return <section className="draft-batch-actions" aria-label={coreGroups.length&&!pendingLinked.length?'母核与变量处理':!coreGroups.length?'相连变量处理':'待处理分组'}>
        {visible.map(entry=>entry.kind==='core'
          ? <div key={entry.key} className="draft-review-row">
              <div><strong>{entry.item.reason} · {entry.item.rows.length} 条</strong>
                {groups.length>1&&<span>{entry.item.name}</span>}</div>
              {onReviewCore&&<button type="button" className="button primary small" onClick={()=>onReviewCore(entry.item)}>核对母核与变量</button>}
            </div>
          : <LinkedReviewRow key={entry.key} block={entry.block} splitPath={linkedSplitPath} onEdit={onEditLinked}/>)}
        {batchItems.length>limit&&<div className="draft-review-more">
          <button type="button" className="text-button" aria-expanded={showAllActions}
            onClick={()=>setShowAllActions(!showAllActions)}>
            {showAllActions?'收起其余待处理分组':`另有 ${hiddenCount} 组待处理`}
            <ChevronDown size={14} aria-hidden="true"/>
          </button>
        </div>}
      </section>
    })()}

    {!assigning&&chainReport&&<LinkedChainReport key={chainReport.job_id+chainReport.status} report={chainReport}
      structure={draft.structures[chainReport.group]} onApply={onApplyChain}
      splitPath={linkedSplitPath} onSaveRepair={onSaveChainRepair} onEditLinked={onEditLinked} onLocate={onLocate}/>}
    {limitChange!==null&&onToggleLimits&&<LimitPreview key={limitsPath+':'+limitChange} path={limitsPath} enable={limitChange}
      before={scope} total={source?.records.length??'—'} busy={limitsBusy}
      onSave={onToggleLimits} onClose={()=>setLimitChange(null)}/>}
    {subDefinitions.length>0&&<div className="draft-sub-definitions" aria-label="已拆分的子 R 位">
      <strong>已拆分的子 R 位：</strong>
      {removeError&&<p role="alert" className="field-error">{removeError}</p>}
      <div className="chips">
        {subDefinitions.map(split=><span className="chip split-summary-chip" key={split.id}>
          <span>{split.formula_label} · {split.site_label || `R${split.site}`} → {split.variables.join('、')}（覆盖 {split.matched_count} 种片段）</span>
          {onRemoveSplit&&<button type="button" className="text-button" disabled={Boolean(removingSplitId)}
            onClick={()=>removeSplit(split)} aria-label={`撤销 ${split.site_label || `R${split.site}`} 的 ${split.variables.join('、')} 拆分`}>
            {removingSplitId===split.id?'撤销中…':'撤销'}
          </button>}
        </span>)}
      </div>
    </div>}
    <div className="draft-paper">
      {draft.body.map((block,index)=>{
        if (block.kind==='text') return <p className={'draft-line '+block.role} key={index}>{definition(block)}</p>
        if (block.kind==='formula') return <figure className="draft-formula" key={index}>
          <Mol smiles={block.smiles} xSites={block.x_sites} monochrome alt={block.label+'结构式'}
            onEdit={onEditFigure ? ()=>editFigure(block) : undefined} editLabel={'编辑结构 '+block.label}/>
          <figcaption>
            {onSelectGroup?<button type="button" className={'chip '+(selectedGroup===block.group?'selected':'')}
              aria-pressed={selectedGroup===block.group} onClick={()=>onSelectGroup(block.group)}>{block.label}</button>:block.label}
            {block.linked_r&&!block.linked_r_pending&&onEditLinked&&<button type="button" className="button secondary small"
              onClick={()=>onEditLinked(block.group)}>{block.linked_chain&&block.linked_sites.length===2 ? '调整切分位置' : '核对相连变量'}</button>}
          </figcaption>
        </figure>
        return <div className="draft-figure-grid" key={index}>
          {block.figures.map(item=><figure key={item.group}>
            <Mol smiles={item.smiles} monochrome alt={item.label+'结构式'}
              onEdit={onEditFigure ? ()=>editFigure(item) : undefined} editLabel={'编辑结构 '+item.label}/>
            <figcaption>{item.label}</figcaption>
          </figure>)}
        </div>
      })}
      {!!fixed.length&&onSelectGroup&&<select className="draft-fixed-select" aria-label="查看固定结构" value={fixed.some(item=>item.group===selectedGroup)?selectedGroup:''}
        onChange={event=>onSelectGroup(event.target.value||null)}>
        <option value="">查看固定结构（{fixed.length} 个）</option>
        {fixed.map(item=><option key={item.group} value={item.group}>{item.label}</option>)}
      </select>}
    </div>
    {fragment&&<FragmentDialog fragment={fragment} onClose={()=>setFragment(null)} onRemoveSplit={onRemoveSplit}/>}
  </section>
}

import { splitMissing } from '../../app/workspaceStatus'
import React, { useEffect, useRef, useState } from 'react'
import { ZoomIn } from 'lucide-react'
import { api, discardTicket } from '../../services/api'
import { usePreviewTicket } from '../revisions/RevisionSave'
import { Modal, Mol, formatPatentText } from '../../components/WorkbenchUi'
import { AuditDetails, checkStatus } from './ClaimEvidence'

export function useScopeContinuation(path, digest, refresh) {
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

function extraCaption(scope) {
  const count=scope.extra_count??scope.extra_examples?.length
  if(count==null||!count&&(!scope.complete||scope.work_limited||scope.extra_count==null))return '尚未核完'
  return (!scope.complete||scope.work_limited||scope.extra_count==null?'至少 ':'')+count+' 个'
}

export function DraftScope({scope, inputCount, records, drawing, expanded=false, children}) {
  const distinct=records?.length && records.every(row=>row.key && !row.problems?.length)
    ? new Set(records.map(row=>row.key)).size : null
  const [zoom,setZoom]=useState(null)
  const missing=splitMissing(scope.missing_ids,drawing)
  const pending = scope.missing_ids.length || scope.unverified_ids.length
  const checks = scope.claim_checks || []
  const showChecks = (expanded && checks.length>0) || checks.length>1 || checks.some(item=>!item.complete ||
    item.matched_count!==item.expected_count || item.review?.length || item.stop_notes?.length)
  return <details className="inline-details scope-details" open={expanded} aria-label="权利要求覆盖范围核对">
    <summary>系统正文覆盖编号 {scope.covered_ids.length} / {inputCount}
      {(!scope.complete||scope.work_limited)&&' · 尚未核验完'}
      {!!(scope.extra_count||scope.extra_examples.length)&&
        ' · 还覆盖'+(!scope.complete||scope.work_limited||scope.extra_count==null?'至少':'')+
        ' '+(scope.extra_count??scope.extra_examples.length)+' 个输入以外的结构'}
    </summary>
    {distinct!=null&&distinct<inputCount&&<p>{inputCount} 个输入编号，按规范化结构去重后为 {distinct} 种。</p>}
    {expanded&&!checks.length&&scope.complete&&!scope.work_limited&&!pending&&scope.extra_count===0&&
      !scope.extra_examples.length&&<p>本次核算未发现输入清单以外的结构。</p>}
    {showChecks&&<div role="group" aria-label="逐项覆盖范围">
      {checks.map(item=><p key={item.claim_id}>
        <strong>权利要求 {item.number}</strong>
        {!item.complete&&<strong> · 核算未完成</strong>}
        {' · 命中 '}{item.matched_count} / {item.expected_count} 个结构
        {item.extra_count>0&&<strong> · 已发现{!item.complete&&'至少'} {item.extra_count} 个额外结构</strong>}
        {!!item.limited_groups?.length&&' · 已限定组合'}
        {!!item.conditional_groups?.length&&' · 已注明适用条件'}
        {item.review?.map(reason=><span key={reason}> · {reason}</span>)}
        {item.stop_notes?.map(reason=><span key={reason}> · {reason}</span>)}
      </p>)}
    </div>}
    {children}
    {!!missing.other.length&&<p className="scope-ids">未覆盖编号 {missing.other.join('、')}</p>}
    {!!missing.excluded.length&&<p className="scope-ids">本图已排除且未覆盖 {missing.excluded.join('、')}</p>}
    {!!scope.unverified_ids.length&&<p className="scope-ids">尚未核实编号 {scope.unverified_ids.join('、')}</p>}
    {!showChecks&&!!scope.limited_groups?.length&&<p>已按正文列出的关联条件核对允许组合。</p>}
    {scope.child_combinations>0&&<p>另核对了 {scope.child_combinations} 组子变量独立搭配。</p>}
    {scope.input_issue_count>0&&<p>{scope.input_issue_count} 条输入待确认。</p>}
    {scope.review?.map(reason=><p key={reason}>{reason}</p>)}
    {scope.work_limited&&!checks.some(item=>item.stop_notes?.length)&&<p>已达到组合核算上限。</p>}
    {!!scope.extra_examples.length&&<>
      <p>以下为清单外结构。如需限制搭配，请核对组合条件。</p>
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

export function LimitPreview({path, enable, before, total, busy, onSave, onClose}) {
  const [result,setResult]=useState(null)
  usePreviewTicket(result?.preview_id)
  const [error,setError]=useState('')
  const [saveError,setSaveError]=useState('')
  const [attempt,setAttempt]=useState(0)
  useEffect(()=>{
    let active=true
    api(path+'?enable='+enable)
      .then(value=>{if (active) setResult(value);else discardTicket(value?.preview_id)})
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,enable,attempt])
  const scope=result?.draft_scope
  const possible=scope && (!enable || scope.limited_groups.length>0)
  return <Modal title={enable?'预览取代基组合限制':'取消取代基组合限制'} pending={busy&&'正在更新取代基组合限制…'} onClose={()=>{if (!busy) onClose()}}>
    <div className="dialog-form">
      {error?<p role="alert" className="field-error">{error}</p>:!scope?<p role="status">正在预览权利要求覆盖范围…</p>:<>
        <strong>清单外结构 {extraCaption(before)} → {extraCaption(scope)}</strong>
        <span>草稿覆盖分子 {before.covered_ids.length} → {scope.covered_ids.length} / {total}</span>
        <p>{enable?'按已列组合约束变量搭配，可能收窄权利要求覆盖范围。':'取消可选的取代基组合限制后，可能产生额外结构。从属项中明确指定的配对和化学适用条件仍会保留。'}</p>
        {result.risks?.map(risk=><p key={risk} className="alert warn">{risk}</p>)}
        <DraftScope scope={scope} inputCount={total}/>
        {result.status!=='verified'&&<p role="status">{checkStatus[result.status]||'仍需核对'}，保存后仍为待核对稿。</p>}
        {result.issues.length>0&&<AuditDetails issues={result.issues}/>}
        {!!result.paragraphs.length&&<details className="limit-paragraphs" open={result.paragraphs.reduce((n,p)=>n+p.text.length,0)<260}>
          <summary>查看组合限定原文</summary>
          {result.paragraphs.map((line,index)=>
          <p key={index}>{index===0||line.group!==result.paragraphs[index-1].group?<strong>{line.group} · </strong>:null}
            {formatPatentText(line.text,'limit-'+index)}</p>)}</details>}
        {!possible?<p role="alert">未能生成可核对的限定，请核对变量和片段。</p>:
          saveError||!result.preview_id?<p role="alert" className="field-error">{saveError||'缺少保存前检查凭据，请重新预览。'}</p>:
          <button className="button primary" type="button" disabled={busy} onClick={async()=>{
            try { await onSave(enable,result.preview_id);onClose() }
            catch (err) { setSaveError(err.message) }
          }}>{busy?'正在保存…':enable?'写入限定并生成新版本':'取消限定并生成新版本'}</button>}
      </>}
      {(error||saveError||(possible&&!result.preview_id))&&<button type="button" className="button secondary" disabled={busy}
        onClick={()=>{setError('');setSaveError('');setResult(null);setAttempt(n=>n+1)}}>重新预览</button>}
    </div>
  </Modal>
}

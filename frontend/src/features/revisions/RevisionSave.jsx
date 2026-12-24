import React, { useEffect, useRef, useState } from 'react'
import { ActionStatus } from '../../components/WorkbenchUi'
import { api, discardTicket } from '../../services/api'
import Fragment from '../substituents/review/AssignmentFragment'
import '../substituents/review/AnchorReview.css'

// Allow a trial to move between the current view and "return to original"
// in one render, including React's immediate effect replay in development.
const views = new Map()
export function usePreviewTicket(id) {
  useEffect(()=>{
    if (!id) return
    views.set(id,(views.get(id)||0)+1)
    return ()=>{
      views.set(id,views.get(id)-1)
      queueMicrotask(()=>{
        if (views.get(id)!==0) return
        views.delete(id)
        discardTicket(id)
      })
    }
  },[id])
}

export function DecisionDialog({ title, busy, pending = '正在保存新版本…', onBack, children, className = '' }) {
  const ref = useRef(null)
  useEffect(() => {
    const dialog = ref.current
    dialog.showModal()
    // React's autoFocus runs before a native dialog is open. Choose the safe action after showModal.
    dialog.querySelector('[data-initial-focus]')?.focus({preventScroll:true})
    return () => dialog.close()
  }, [])
  return <dialog className={'core-decision '+className} ref={ref} aria-label={title}
    onKeyDown={event=>event.stopPropagation()}
    onCancel={event=>{event.preventDefault(); if (!busy) onBack()}}>
    <h2>{title}</h2>
    {busy&&<ActionStatus floating>{pending}</ActionStatus>}
    {children}
  </dialog>
}

const checks = {
  inputs:'输入编号', variables:'变量定义', reconstruction:'逐条还原', assignments:'取代基分配',
  fragments:'正文片段', scope:'权利要求覆盖范围', reference:'参考通式对齐',
}

export const planBlocked = item => Boolean(item?.blocked_reasons?.length)

export function migrationNotes(item) {
  const distance = item?.history_distance
  const history = distance > 1 ? [`按往前第 ${distance} 个版本的取值逐条还原核对。`]
    : distance === 1 || item?.history ? ['已用上一版取值逐条还原核对。'] : []
  return [...history, ...(item?.migrations || [])]
}

function AnchorExamples({ examples }) {
  const [open, setOpen] = useState(false)
  return <details className="anchor-examples" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>对照不同分配结果（示例 {examples.length} 条）</summary>
    {open && <p>两种分配结果都能还原。确认后采用“本次拟保存”栏中的取值，组合限定仍需单独核对。</p>}
    {open && examples.map(row=><div key={row.id}>
      <strong>{row.group} · {row.id}</strong>
      <div className="anchor-example-pair">
        {[['本次拟保存',row.proposed],['另一种可还原的分配结果',row.alternative]].map(([title,parts])=>
          <div key={title}>
            <span>{title}</span>
            <div className="drawing-terms">
              {parts.map((term,i)=><Fragment key={i} term={term} labels={row.labels}/>)}
            </div>
          </div>)}
      </div>
    </div>)}
  </details>
}

export function SaveImpact({ item, drawing=false, firstDraft=false }) {
  const extras=item.extra_count ?? item.extras
  // Combine only matching lower bounds or matching exact counts.
  const extraRisk='权利要求 1 的额外结构核对结果发生变化，本次'+(item.scope_complete?'共':'至少')+'发现 '+extras+' 个。'
  const combine=drawing&&firstDraft&&extras>0&&item.claim_deltas?.length===1
  const risks=(item.risks||[]).filter(risk=>!(combine&&risk===extraRisk))
  const pending=Object.keys(checks).filter(key=>item.checks?.[key]===false &&
    !(key==='scope' && (extras || !item.scope_complete)))
  return <>
    {(!firstDraft||!drawing)&&(!drawing||item.before!==item.after||item.lost.length>0)&&<b className={item.lost.length || !item.after ? 'core-loss' : ''}>还原一致 {item.before} → {item.after} / {item.total}</b>}
    {!drawing&&item.scope_covered!=null&&(item.scope_complete||item.scope_lost?.length>0)&&<span>草稿已覆盖 {item.scope_covered} / {item.total}{!item.scope_complete && ' · 范围尚未核完'}</span>}
    {item.manuscript&&<details open={!!item.manuscript.affected.length}>
      <summary>保留人工文字 {item.manuscript.preserved} 段 · 需核对 {item.manuscript.affected.length} 段</summary>
      {item.manuscript.affected.map(p=><div key={p.key}><p>原人工段落　{p.previous}</p>
        <p>{p.system?'新结构对应文字　'+p.system:'新结构中未找到对应段落，保留旧文供核对。'}</p></div>)}
    </details>}
    {planBlocked(item) && <div role="alert" className="core-blocked">
      <strong>此方案暂时无法保存</strong>
      {item.blocked_reasons.map((reason,index)=><div key={index}>{reason}</div>)}
    </div>}
    {migrationNotes(item).map((note,index)=><span key={index} className="core-migration">{note}</span>)}
    {risks.map(risk=><strong key={risk} className={risk.includes('额外结构')?'ws-scope-note':'core-loss'}>{drawing&&risk==='有已回拼的编号转入其它通式，请确认归组。'
      ?'已还原的编号中有通式变动，请核对分组。':risk}</strong>)}
    {!!item.anchor_examples?.length && <AnchorExamples examples={item.anchor_examples}/>}
    {item.reasons?.map(({reason,count})=><span className="core-loss" key={reason}>{count} 条 · {reason}</span>)}
    {!!extras&&!risks.includes(extraRisk) && <span className="ws-scope-note">{drawing?'清单外结构':'范围提示 · 发现'}{(!item.scope_complete||item.extra_count==null)&&'至少'} {extras} 个{!drawing&&'额外结构'}</span>}
    {!!pending.length && <span className="core-loss">{pending.map(key=>checks[key]).join('、')}需核对</span>}
    {[[item.lost,'不再还原一致'],[item.scope_lost,'成文不再确认覆盖'],[firstDraft?null:item.gained,'新增还原一致'],[firstDraft?null:item.changed,'取值变化'],
      [item.anchor_moved_ids,'位置或切口变化'],[item.ambiguous_ids,'存在多种分配结果'],[item.anchor_unverified_ids,'位置待核对']]
      .map(([ids,title])=>ids?.length>0 && <details key={title}><summary>{title}（{ids.length}）</summary>{ids.join('、')}</details>)}
  </>
}

const applyPath=(root,id)=>root+'/revisions/'+id+'/changes/apply'

export function applyConfirmedChange(root, baseId, previewId) {
  if (!baseId || !previewId) throw new Error('缺少保存前检查凭据，请重新预览。')
  return api(applyPath(root,baseId),{method:'POST',body:{preview_id:previewId,choice:'strict',confirmed:true}})
}

// LimitPreview always passes (enable, previewId), including for cancellation of limits.
export async function saveCombinationLimits(root, revision, enable, previewId, onSaved) {
  const result = await applyConfirmedChange(root, revision, previewId)
  await onSaved(result,enable ? '已写入取代基组合限制并重新核算。' : '已取消取代基组合限制并重新核算。')
}

// Each confirmation belongs to one request. Returning to editing always discards its token.
export function useStage1Save(root) {
  const [pending,setPending] = useState(null)
  const request = useRef(null)
  useEffect(()=>()=> {
    request.current?.decide?.(false)
    request.current = null
  }, [root])

  async function saveChange(baseId, path, body, checkCanvas) {
    if (request.current) throw new Error('请先完成上一次保存。')
    const current = {}
    request.current = current
    try {
      return await api(path,{method:'POST',body})
    } catch (error) {
      const detail = error.detail
      if (error.status!==409 || detail?.code!=='stage1_confirmation_required') throw error
      current.ticket = detail.preview_id
      if (!baseId || detail.apply_path!==applyPath(root,baseId) || !detail.preview_id || !detail.strict) {
        throw new Error('无法核对本次保存对应的版本，请重新检查。')
      }
      if (request.current!==current) throw new DOMException('编辑已结束。','AbortError')
      checkCanvas?.()
      const confirmed = await new Promise(resolve=>{
        current.decide = answer=>{
          if (request.current!==current || !current.decide) return
          current.decide = null
          if (answer) setPending(previous=>({...previous,busy:true}))
          resolve(answer)
        }
        setPending({item:detail.strict,decide:current.decide,busy:false})
      })
      if (!confirmed || request.current!==current || planBlocked(detail.strict)) throw new DOMException('已取消保存。','AbortError')
      checkCanvas?.()
      return await applyConfirmedChange(root,baseId,detail.preview_id)
    } finally {
      discardTicket(current.ticket)
      if (request.current===current) {
        request.current = null
        setPending(null)
      }
    }
  }

  const confirmation = pending && <DecisionDialog title="核对保存影响" className="save-confirmation"
    busy={pending.busy} onBack={()=>pending.decide(false)}>
    <p>将另存新版本，保留待核对项。</p>
    <div className="core-options"><section><SaveImpact item={pending.item}/></section></div>
    <div className="modal-footer">
      <button type="button" className="button secondary" autoFocus disabled={pending.busy}
        onClick={()=>pending.decide(false)}>返回编辑</button>
      <button type="button" className="button primary" disabled={pending.busy || planBlocked(pending.item)}
        onClick={()=>pending.decide(true)}>{pending.busy?'正在保存…':'确认并保存待核对稿'}</button>
    </div>
  </DecisionDialog>
  return {saveChange,confirmation}
}

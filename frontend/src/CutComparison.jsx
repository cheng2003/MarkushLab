import React, { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'

const toolLabels = {inspect:'检查切口与示教', compare:'比较归属差异', trial:'重新试算整批',
  finish:'推荐已核验方案', abstain:'交给人工', request:'请求未完成'}

export function preselected(report) {
  const id = Object.hasOwn(report,'preselected') ? report.preselected : report.selected
  return report.trials.find(t=>t.passed && t.trial===id)
}

// Only for read-only previews. A stopped request must never unlock a newer one or apply late results.
export function usePreviewRequest(onBusy, onError) {
  const active = useRef(null)
  useEffect(()=>()=>active.current?.abort(),[])
  return async (message,path,body,accept)=>{
    if (active.current) return
    const controller = new AbortController()
    active.current=controller
    const stop=()=>{
      if (active.current!==controller) return
      active.current=null
      controller.abort()
      onBusy('')
    }
    onError('')
    onBusy({message,stop})
    try {
      const response=await api(path,{method:'POST',body,signal:controller.signal})
      if (!controller.signal.aborted) accept(response)
    } catch (error) {
      if (!controller.signal.aborted) onError(error.message)
    } finally {
      if (active.current===controller) {
        active.current=null
        onBusy('')
      }
    }
  }
}

// A preview and its selection expire together. Each caller still owns the
// scope of the request, what may be filled in and when the draft is saved.
export function useCutComparison({path, body, instruction, onBusy, onError}) {
  const [preview, setPreview] = useState(null)
  const runPreview = usePreviewRequest(onBusy,onError)
  const request = useRef(0)
  const clear = useCallback(()=>{
    request.current++
    setPreview(null)
  },[])
  function chooseTrial(trial) {
    setPreview(current=>trial.passed && current?.comparison.trials.includes(trial)
      ? {...current, trial} : current)
  }
  async function compare(mode, include) {
    clear()
    const id = request.current
    const message=mode==='local'?'本机正在比较切法并逐条回拼…'
      : mode==='multi'?'正在请求 WorkBuddy AI 多轮试算…':'正在检查单轮推荐的候选切法…'
    await runPreview(message,path+'/compare',{
      ...body, instruction:instruction.trim(), use_model:mode!=='local',
      model_mode:mode==='single'?'single':'multi', include_structures:mode!=='local' && include,
    },comparison=>{
      if (request.current===id) setPreview({comparison:{...comparison,mode},trial:preselected(comparison)})
    })
  }
  return {comparison:preview?.comparison, trial:preview?.trial, chooseTrial, compare, clear}
}

export default function ComparisonControls({title='比较其他切法',children,available,busy,held=[],onClear,onCompare,comparison,selectedTrial,chooseTrial,emptyHint}) {
  const [share,setShare] = useState(false)
  const resultRef=useRef(null)
  useEffect(()=>{
    if (!comparison || !resultRef.current) return
    resultRef.current.closest('details').open=true
    resultRef.current.scrollIntoView({block:'center'})
  },[comparison])
  const empty=comparison?.candidates===0 && !comparison.trials.length
  const requested=comparison && comparison.mode!=='local'
  const heading=empty ? (requested&&comparison.rounds===0?'没有可比较的整批方案，未调用 AI':'没有可比较的整批方案')
    : !requested ? '' : comparison.model_status==='abstained'?'AI 未推荐切法'
    : comparison.model_status==='overridden'?'AI 建议未通过本机优先级核对'
    : comparison.model_status==='recommended'&&comparison.preselected!=null
      ? 'AI 推荐方案 '+comparison.preselected+'，请核对后再填入'
    : comparison.rounds===0?'本次未取得 AI 建议':'未自动选定切法，请核对'
  const run = mode=>{
    const include = share && mode!=='local'
    setShare(false)
    onCompare(mode,include)
  }
  return <details className="chain-compare inline-details">
    <summary>{title}{held.length>0?' · 已留人工 '+held.length+' 条':''}</summary>
    <p>先在本机逐条回拼并核对整批草稿。已选取值和受保护的编号保持原状。选择方案仅用于预览。</p>
    {children}
    <div className="chips">
      <button type="button" className="button secondary small" disabled={busy}
        onClick={()=>run('local')}>本机比较</button>
      {available&&<>
        <button type="button" className="button secondary small" disabled={busy}
          onClick={()=>run('single')}>让 AI 单轮推荐</button>
        <button type="button" className="button secondary small" disabled={busy}
          onClick={()=>run('multi')}>让 AI 多轮试算</button>
      </>}
      {held.length>0&&<button type="button" className="text-button" disabled={busy}
        onClick={onClear}>取消保留 {held.length} 条</button>}
    </div>
    {available&&<small className="muted">以上 AI 按钮会向 WorkBuddy 发送偏好、匿名切口特征、示教匹配数和试算汇总。单轮只选方案，多轮可查询本地工具，最多 3 轮。请勿在偏好中填写机密信息。</small>}
    {available&&<label className="ai-checkbox-row">
      <input type="checkbox" disabled={busy} checked={share} onChange={e=>setShare(e.target.checked)}/>
      仅本次比较向 WorkBuddy 提供最多 3 条分子结构和对应候选片段
    </label>}
    {held.length>0&&<p>本次比较留给人工的编号为 {held.join('、')}。关闭编辑窗口后清除。</p>}
    {!!comparison&&<div role="region" aria-label="切法比较结果">
      <div ref={resultRef} className={heading?'comparison-result':''} role="status">
        {heading&&<strong>{heading}</strong>}
        {empty&&emptyHint ? '。'+emptyHint : comparison.note&&<p>{comparison.note}</p>}
      </div>
      <div className="chips">
        {comparison.local_selected&&<small>{comparison.local_preview===undefined || comparison.local_preview===comparison.local_selected
          ? '本机优先方案' : '未计偏好时排序首项'} {comparison.local_selected}
          {comparison.preselected===null&&'（未预选）'}</small>}
        {!!comparison.local_preview&&comparison.local_preview!==comparison.local_selected&&
          <small>按偏好核对后优先方案 {comparison.local_preview}</small>}
        {comparison.model_selected&&comparison.model_status!=='needs_input'&&<small>模型建议方案 {comparison.model_selected}</small>}
        {comparison.prechecked>0&&<small>本机已核对 {comparison.prechecked} 类切口的化学特征</small>}
        {comparison.rounds>0&&<small>模型请求 {comparison.rounds} 轮</small>}
        {!!comparison.timing&&<small>用时 {((comparison.timing.request_ms??comparison.timing.total_ms)/1000).toFixed(1)} 秒
          {comparison.timing.cache_hits>0&&' · 复用 '+comparison.timing.cache_hits+' 次本机核验'}</small>}
      </div>
      {!!comparison.skipped&&<p>另有 {comparison.skipped} 个候选类别超出本次比较上限。</p>}
      {!!comparison.history?.length&&<details>
        <summary>查看模型调用记录</summary>
        <ol>{comparison.history.map(event=><li key={event.round}>
          {toolLabels[event.tool]||'请求未完成'}
          {event.trial&&' · 方案 '+event.trial}
          {event.evidence&&' · '+event.evidence.length+' 个切口类别'}
          {event.changed!=null&&' · '+event.changed+' 条归属不同'}
          {event.status!=='ok'&&' · 未采用'}
        </li>)}</ol>
      </details>}
      {comparison.trials.map(trial=><button type="button" key={trial.trial}
        className="chain-trial" disabled={busy||!trial.passed}
        aria-pressed={selectedTrial===trial.trial} onClick={()=>chooseTrial(trial)}>
        <b>{trial.source==='local'?'本机':'AI 试算'}方案 {trial.trial}</b>
        <span>{trial.passed?'回拼 '+trial.after+' / '+trial.proposal.repair_preview.total+' · '+trial.classes+' 类':'整批核验未通过'}</span>
        {trial.passed&&<span>{trial.scope_complete?'范围已核完':'范围未核完'} · {trial.extras
          ? <>已发现{!trial.scope_complete&&'至少'} {trial.extras} 个额外结构</> : '本次未发现额外结构'}</span>}
        {trial.preference_match===true&&<small>原子归属符合所填偏好</small>}
        {trial.preference_conflict&&<small>{trial.preference_conflict}</small>}
        {trial.description&&<small className="muted">切口示例 · {trial.description}</small>}
      </button>)}
      {comparison.differences?.map(d=><p className="muted" key={d.trials.join('-')}>
        方案 {d.trials.join(' 和 ')} 有 {d.changed} 条归属不同
        {d.changed>0&&'（'+Object.keys(d.by_site).join('、')+'）'}
        {!!(d.only_first+d.only_second)&&'，另有 '+(d.only_first+d.only_second)+' 条只在其中一份建议中'}
      </p>)}
      {comparison.trials.filter(trial=>trial.passed).length>1&&<small>多个方案可回拼，请根据代表图确认变量归属。</small>}
    </div>}
  </details>
}

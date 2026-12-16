import React, { useEffect, useState } from 'react'
import { Busy } from './common'

function duration(seconds) {
  const value = Math.max(0, Math.floor(seconds))
  return value < 60 ? `${value} 秒` : `${Math.floor(value / 60)} 分 ${value % 60} 秒`
}

export default function GenerationProgress({ job, onRetry, queueInfo = null }) {
  const [startedFallback, setStartedFallback] = useState(() => Date.now() / 1000)
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    const stamp = Date.now() / 1000
    setStartedFallback(stamp)
    setNow(stamp)
    if (!['queued', 'running'].includes(job.status)) return
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [job.id, job.status])
  const timing = job.timing
  const queued = job.status === 'queued'
  const failed = job.status === 'failed'
  const startedAt = timing?.started_at || (job.status === 'running' ? startedFallback : null)
  const elapsed = startedAt ? Math.max(0, now - startedAt) : 0
  const estimate = timing?.estimate_seconds
  const totalFormula = job.kind === 'total_formula'
  const assisted = job.kind === 'total_formula_assisted'
  const chain = job.kind === 'linked_chain_ai'
  const upper = job.kind === 'upper_layering'
  const hasTotal = Boolean(timing?.total)
  const title = upper ? 'AI 正在生成上位分层草稿' : chain ? 'AI 辅助归类' : assisted ? '正在用 WorkBuddy 查找通式' : totalFormula ? '正在试算总通式' : job.kind === 'scaffolds' ? '正在生成通式与基础草稿' : '正在核算基础草稿'
  if (totalFormula&&!failed) return <section className="total-progress" aria-label="总通式试算进度">
    <Busy>{title}</Busy>
    <span>{queued?'排队中':`已用 ${duration(elapsed)}`}</span>
    <progress aria-label="总通式处理阶段" max={timing?.total||1} value={queued||!hasTotal?undefined:timing.completed}/>
    {estimate&&<span>预计约 {duration(estimate[0])}–{duration(estimate[1])}</span>}
  </section>
  return <section className={'generation-progress panel' + (chain || upper ? ' chain-job-progress' : '') + (failed ? ' failed' : '')}
    aria-label={upper?'分层稿生成进度':chain?'AI 归类进度':assisted?'模型通式进度':totalFormula?'总通式试算进度':'草稿处理进度'}>
    <div className="generation-progress-head">
      <strong>{failed ? (upper?'分层稿生成失败':assisted?'模型请求失败':'通式生成失败') : <Busy>{title}</Busy>}</strong>
      <span>{queued ? '排队中' : `已用 ${duration(failed ? timing?.elapsed_seconds || 0 : elapsed)}`}</span>
    </div>
    <div className="generation-progress-stage" role="status">
      {failed ? job.error : queued ? '等待前面的任务完成后开始处理' : chain&&hasTotal?'本机'+job.progress:job.progress}
      {!failed && queueInfo?.waiting > 0 && `（当前 AI 通道忙碌 ${queueInfo.active}/${queueInfo.max_concurrency}，已自动排队）`}
    </div>
    {!failed && <progress aria-label={upper?'分层稿生成阶段':chain?'AI 归类与回拼进度':totalFormula?'总通式处理阶段':job.kind === 'scaffolds' ? '通式生成进度' : '覆盖核算进度'}
      max={timing?.total || 1} value={queued || !hasTotal ? undefined : timing.completed}/>}
    {chain ? (!failed && !queued && hasTotal && <div className="generation-progress-meta">
      已回拼检查 {timing.completed} / {timing.total} 条候选
    </div>) : <div className="generation-progress-meta">
      {!queued && !failed && timing && <span>已完成 {timing.completed} / {timing.total} 个阶段，各阶段耗时不同</span>}
      {!failed && (estimate ? <span>预计总耗时：约 {duration(estimate[0])}–{duration(estimate[1])}（参考 {timing.estimate_samples} 次相近任务）</span>
        : <span>{queued ? '开始处理后显示耗时估计' : '同类任务耗时记录不足，暂无法可靠估时'}</span>)}
    </div>}
    {!queued && !failed && estimate && elapsed > estimate[1] &&
      <p className="muted">已超过参考耗时，仍在处理上述阶段，完成后会自动显示结果。</p>}
    {failed && onRetry && <button type="button" className="button secondary small" onClick={onRetry}>重试生成</button>}
  </section>
}

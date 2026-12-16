import React from 'react'
import { issueName } from './api'

const status = {automatic:'自动匹配',selected:'按选择采用',undecided:'切法待选',protected:'受保护',
  excluded:'本图排除',undo:'撤回示教',invalid:'导入异常',unmatched:'暂未匹配'}

export function DrawingSummary({summary,saved}) {
  if (!summary) return null
  const {rows,applied,total,verified,retained} = summary
  return <details className="drawing-summary">
    <summary>
      {saved?'保存时本图采用':'本图拟采用'} {applied} / {total} · 沿用原组 {retained} 条 · 整稿回拼 {verified} / {total}
    </summary>
    <p>按原始输入逐行列出。本图采用数包含已选取值，位置归属与成文范围另行核对。</p>
    <div>{rows.map(row=><p key={row.line}>
      <b>{row.id||'第 '+row.line+' 行'}</b> · {status[row.status]}
      {row.retained.length>0&&' · 沿用 '+row.retained.join('、')}
      {row.review&&' · 核验有疑点'}
      {row.reason&&' · '+row.reason.split('、').map(k=>issueName[k]||k).join('、')}
    </p>)}</div>
  </details>
}

function ModelAdvice({advice,onPick}) {
  if (!advice) return null
  if (advice.pending) return <p role="status">WorkBuddy 正在后台核对。可以直接调整或保存，迟到的建议会失效。</p>
  const interpreted = advice.interpretation
  const choice = advice.trials?.find(t=>t.trial===(interpreted?.trial||advice.selected))?.proposal
  return <div>
    <p>WorkBuddy {advice.rounds>0&&'已请求 '+advice.rounds+' 轮'} · {advice.note||'建议仅供核对，请确认切口。'}</p>
    {interpreted&&<p>模型理解为 {Object.entries(interpreted.conditions).map(([k,v])=>k+' 取'+v).join('，')}</p>}
    {choice&&<button className="button secondary small" type="button" onClick={()=>onPick(choice)}>
      确认理解并填入第 {advice.family.slice(1)} 类切法 {choice.choice.slice(1)}
    </button>}
  </div>
}

export default function DrawingReview({report,advice,pending,onPick}) {
  if (!report) return null
  const {questions,preflight,attempts,comparisons,alternatives} = report
  const skipped = comparisons.reduce((n,c)=>n+c.skipped,0)
  return <section className="drawing-review" aria-label="自动预检">
    <strong>{questions.length?'有 '+questions.length+' 类归属待选':'当前没有待选切法'}
      {pending>0&&' · 另有 '+pending+' 条未解决'}
      {attempts>0&&' · 已比较 '+attempts+' 个方案'}</strong>
    <DrawingSummary summary={report.drawing_summary}/>
    {report.drawing_summary&&<p>
      {preflight.scope_complete?'已核算正文范围':'正文范围尚未核完'}，发现{!preflight.scope_complete&&'至少 '}
      {preflight.extra_count} 个额外结构。{report.preview_id&&'本批全部核验通过，确认后保存。'}
    </p>}
    {preflight.preference_review&&<p className="field-error">偏好待确认 · {preflight.preference_review}</p>}
    {preflight.blocked_reasons?.map((s,i)=><p className="field-error" key={i}>{s}</p>)}
    {!!preflight.risks?.length&&<details><summary>查看 {preflight.risks.length} 项影响</summary>
      {preflight.risks.map((r,i)=><p key={i}>{r}</p>)}</details>}
    {!!alternatives.length&&<div>
      <strong>相同输入的其他写法</strong>
      {alternatives.map(a=><p key={a.key}>{a.label} · 回拼 {a.verified} 条 · 额外结构
        {a.scope_complete?' ':'至少 '}{a.extra_count} 个</p>)}
      <p>以上仅作范围对照。是否允许直连、氢或自由组合，需由撰写人决定。当前取值保持不变。</p>
    </div>}
    {questions.slice(0,3).map(q=><p key={q.family}>第 {q.family.slice(1)} 类（{q.ids.length} 条） · {q.reason}</p>)}
    {questions.length>3&&<p>其余 {questions.length-3} 类见下方列表。</p>}
    {!!skipped&&<p>另有 {skipped} 个候选未做整稿试算。</p>}
    {comparisons.length>0&&<details><summary>查看各切法的整稿回拼与范围</summary>
      {comparisons.map(c=><div key={c.family}>
        <b>第 {c.family.slice(1)} 类</b>
        {!c.options.length&&<p>本次没有通过核验的切法。</p>}
        {c.options.map(o=><p key={o.option}>切法 {o.option.slice(1)} · 回拼 {o.after} 条 · 额外结构
          {o.scope_complete?' ':'至少 '}{o.extra_count} 个</p>)}
      </div>)}
    </details>}
    <ModelAdvice advice={advice} onPick={onPick}/>
  </section>
}

import React from 'react'
import { issueName } from './api'
import { preselected } from './CutComparison'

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
  if (advice.pending) return <p role="status">WorkBuddy 正在后台核对。可以直接调整或保存，迟到的建议会失效。
    <button className="text-button" type="button" onClick={advice.stop}>停止等待</button></p>
  const interpreted = advice.interpretation
  const choice = (interpreted ? advice.trials.find(t=>t.trial===interpreted.trial)
                              : advice.trials && preselected(advice))?.proposal
  const combined = advice.combined
  return <div>
    <p>WorkBuddy {advice.rounds>0&&'已请求 '+advice.rounds+' 轮'} · {advice.note||'建议仅供核对，请确认切口。'}</p>
    {interpreted&&<p>模型理解为 {Object.entries(interpreted.conditions).map(([k,v])=>k+' 取'+v).join('，')}</p>}
    {combined&&<div>
      <p>按同一条件在本机复验 {combined.ids.length} 条，整稿回拼 {combined.after} 条，额外结构{combined.scope_complete?' ':'至少 '}{combined.extra_count} 个。</p>
      <details><summary>查看符合条件的编号</summary>{combined.picks.map(p=>
        <p key={p.family}>第 {p.family.slice(1)} 类切法 {p.option.slice(1)} · {p.ids.join('、')}</p>)}</details>
      <button className="button secondary small" type="button" onClick={()=>onPick(combined)}>
        确认理解并填入 {combined.picks.length} 类共 {combined.ids.length} 条
      </button>
    </div>}
    {choice&&<button className="button secondary small" type="button" onClick={()=>onPick(choice)}>
      确认理解并填入第 {advice.family.slice(1)} 类切法 {choice.choice.slice(1)}
    </button>}
  </div>
}

export default function DrawingReview({report,advice,pending,onPick,onScope}) {
  if (!report) return null
  const {questions,preflight,attempts,comparisons,alternatives} = report
  const skipped = comparisons.reduce((n,c)=>n+c.skipped,0)
  return <section className="drawing-review" aria-label="自动预检">
    <strong>{report.question_count?'有 '+report.question_count+' 个归属问题待选':'当前没有待选切法'}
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
      {alternatives.map(a=><div key={a.key} className="drawing-shared-actions">
        <p>{a.label} · 回拼 {a.verified} 条 · 额外结构{a.scope_complete?' ':'至少 '}{a.extra_count} 个</p>
        <button type="button" className="button secondary small" onClick={()=>onScope(a.key)}>预检{a.label}</button>
      </div>)}
      <p>请核对是否允许直连、氢或自由组合。预检不会改稿，确认保存后可以撤回切法。</p>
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

export function SharedDecisions({items,untouched,choices,available,onPick,unchanged}) {
  if (!items?.length) return null
  return items.map(q=>{
    const remaining = q.ids.filter(untouched)
    if (!remaining.length) return null
    const prior = q.taught.filter(id=>available(id)&&choices.get(id))
    const manual = q.ids.filter(id=>available(id)&&choices.get(id))
    const compatible = q.choices.filter(c=>manual.every(id=>c.picks.some(p=>p.ids.includes(id)&&p.option===choices.get(id))))
    const linked = prior.length===q.taught.length&&q.taught.length>0&&unchanged
    const hint = linked?q.suggested:manual.length>0&&compatible.length===1?compatible[0].key:null
    const conflict = !compatible.length||linked&&q.conflict
    return <section className="drawing-review" key={q.atom+q.ids[0]} aria-label="共同切口">
      <strong>{q.atom}归给哪一侧？</strong>
      <p>涉及 {q.families.length} 类，{remaining.length} 条待选。只填入未决定的行，已选项和例外保持原状。</p>
      {conflict&&<p className="field-error">已有选择不一致，不推断共同偏好。请核对例外。</p>}
      {!conflict&&hint&&<p>{linked?'上次示教的 '+prior.join('、'):'本次已选的 '+manual.join('、')} 可供参照，仍需确认。</p>}
      <details><summary>查看待选编号和各类切法</summary>
        {q.choices.map(c=><p key={c.key}>{q.atom}归 {c.label} · {c.picks.map(p=>{
          const ids=p.ids.filter(untouched)
          return ids.length?'第 '+p.family.slice(1)+' 类切法 '+p.option.slice(1)+'（'+ids.join('、')+'）':''
        }).filter(Boolean).join('，')}</p>)}
      </details>
      <div className="drawing-shared-actions">
        {q.choices.map(c=><div key={c.key}>
          <button type="button" className="button secondary small" onClick={()=>onPick(c)}>
            {q.atom}归 {c.label} · 填入 {remaining.length} 条
          </button>
          {!conflict&&hint===c.key&&<small>与参照一致</small>}
          {unchanged&&<p>整稿回拼 {c.after} 条 · 额外结构{c.scope_complete?' ':'至少 '}{c.extra_count} 个</p>}
        </div>)}
      </div>
      {!unchanged&&<p>已有调整，请以重新预检的整稿结果为准。</p>}
    </section>
  })
}

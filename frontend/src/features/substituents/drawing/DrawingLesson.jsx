import React, {useLayoutEffect,useMemo,useState} from 'react'
import {Sparkles} from 'lucide-react'
import {ActionStatus} from '../../../components/WorkbenchUi'
import {usePreviewRequest} from '../../../services/aiPreview'
import {VerifiedPicks,brief} from './DrawingReview'
import LessonGuide from './LessonGuide'

function ruleName(words) {
  if(words.some(w=>w.startsWith('仅')))return brief(words)
  if(words.includes('直链亚烷基'))return '直链亚烷基'
  if(words.includes('环及全部外侧取代基'))return (words.includes('含芳环')?'芳环':'环')+'及外侧取代基'
  if(words.includes('饱和碳链'))return '饱和碳链'
  return brief(words)
}

function LessonAnalysis({report,onInspect,busy,onQuestion}) {
  const analysis=report.analysis
  const reasons=Object.entries(report.reasons||{})
  const groups=analysis?.groups||[]
  return <>
    {analysis?.summary&&<p>{analysis.summary}</p>}
    {analysis?.model&&<small>本次请求的模型 · {analysis.model}</small>}
    {analysis?.question&&<div>
      <p>是否按“{analysis.question.instruction}”处理？{analysis.question.description}</p>
      <p>可唯一匹配 {analysis.question.count} 条，另有 {analysis.question.summary.remaining} 条待核对。仅带入上面显示的规则，不会带入其他偏好。若有遗漏，请先补全。</p>
      <button type="button" className="text-button" disabled={busy} onClick={()=>onQuestion(analysis.question.instruction)}>将这条规则放入要求栏</button>
    </div>}
    {analysis?.review&&<details className="drawing-risk">
      <summary>只供逐条核对 · 新增 {analysis.review.rows.length} 条，范围未核完</summary>
      <p>试算至少有 {analysis.review.extra_count} 个清单外组合。点击编号查看原候选，不自动选择。</p>
      {analysis.review.rows.map(row=><p key={row.id}>
        <button type="button" className="text-button" disabled={busy} onClick={()=>onInspect(row.id)}>{row.id}</button>
        {' · 第 '+row.family.slice(1)+' 类，建议看拆分方式 '+row.option.slice(1)}
      </p>)}
    </details>}
    {!!analysis?.steps?.length&&<details>
      <summary>查看分析过程</summary>
      {analysis.steps.map(({title,detail,gained},i)=><p key={i}><strong>{title}</strong>　{detail}
        {analysis.steps.length>1&&!!gained?.length&&<> 新增编号 {gained.join('、')}。</>}
      </p>)}
    </details>}
    {reasons.map(([reason,ids])=>{
      const remaining=new Set(ids)
      return <details key={reason}>
        <summary>{reason} · {ids.length} 条</summary>
        {groups.map((group,i)=>{
          const matches=group.ids.filter(id=>remaining.delete(id))
          return !!matches.length&&<p key={i}>{group.reason!==reason&&<>{group.reason}　</>}{matches.join('、')}</p>
        })}
        {[...remaining].join('、')}
      </details>
    })}
    {!reasons.length&&groups.map(({reason,ids},i)=>
      <details key={i}><summary>{reason} · {ids.length} 条</summary><p>{ids.join('、')}</p></details>)}
  </>
}

export default function DrawingLesson({onReport,onInspect,path,base,context,examples,canAsk,busy,initial,onApply,anchor,back,guide}) {
  const [text,setText]=useState(initial||'')
  const [pending,setPending]=useState(null)
  const [response,setResponse]=useState(null)
  const body={...base,example_ids:examples,instruction:text.trim()}
  const token=JSON.stringify(body)
  // Invalidate even if a change is undone. Allow manual edits while a lesson
  // runs, and cancel this preview before inspecting or saving a different one.
  const snapshot=useMemo(()=>({path,token}),[path,token])
  const run=usePreviewRequest(
    state=>setPending(state&&{...state,snapshot}),
    message=>setResponse(message?{snapshot,message}:null),
  )
  useLayoutEffect(()=>{
    if(pending&&(busy||pending.snapshot!==snapshot))pending.stop()
  },[busy,pending,snapshot])
  const {message,report}=response?.snapshot===snapshot?response:{}
  const disabled=!!pending||(!examples.length&&!text.trim())
  function inspect(ai){
    const start=performance.now()
    run('正在逐条核对切口和回拼结果…',path+'/learn',{...body,use_model:ai,consent:ai,...(ai?{refine:true}:{})},
      report=>{setResponse({snapshot,report});onReport(report,performance.now()-start)})
  }
  return <details className="drawing-lesson" ref={anchor}>
    <summary>按要求和示范批量拆分{examples.length>0?' · 已示范 '+examples.length+' 条':canAsk?' · 可用 AI':''}</summary>
    <div className="drawing-review">
      {back}
      <p>{examples.length?'手选示范 · '+examples.join('、'):
        '填写要求，或手选拆分方式后勾选要用作示范的编号。'} 只分析未选编号。建议先用本机核对。</p>
      {canAsk&&examples.length>=2&&<small>想找共同规律，可输入“归纳示范”后点 AI 分析。可在中文逗号后补充偏好。模型只建议先确认哪条规则。</small>}
      <details>
        <summary>怎样用一条要求处理不同片段？</summary>
        {base.expected_head&&<p>未改选时，输入“沿用上次示范”可在本机复核同一稿件中有来源记录的旧版示范。本轮勾选不会留作下次示范。</p>}
        <p>例如“R1、R2各留一个重原子，R2不含氮”。已勾选至少两条手选示范时，可写“R1、R2按示范的重原子数”，或写“按示范分组”分别核对不同切口环境。请换成本图的位置名称。明确规则由本机直接核对。</p>
      </details>
      <div className="form-strip">
        <input aria-label="本次批量拆分要求" maxLength={300} value={text}
          placeholder="例如，靠母核的醚氧单列，中间碳链归一段，芳环连同取代基归末段"
          onChange={e=>setText(e.target.value)}/>
        {canAsk&&<button type="button" className="button ai small" disabled={disabled} onClick={()=>inspect(true)}>
          <Sparkles size={15}/>AI 分析</button>}
        <button type="button" className="button secondary small" disabled={disabled} onClick={()=>inspect(false)}>本机核对</button>
      </div>
      {canAsk&&<small>点击 AI 分析时，明确分组、长度规则和上次示范由本机直接核对。需要模型时将向 WorkBuddy 发送本次要求、匿名片段特征或候选汇总。手填偏好会发给模型，请勿包含编号和结构。通常使用 Flash，复杂的示范比较可使用 Pro。必要时会发送本轮核对的汇总计数来修正规则，最多 3 轮。请勿填写项目机密。本机核对不发送这些内容。</small>}
      {pending&&<div role="status">
        <ActionStatus>{pending.message}</ActionStatus>
        <button type="button" className="text-button" onClick={pending.stop}>停止分析</button>
      </div>}
      {guide&&!report&&!pending&&<LessonGuide key={path+token} {...guide} path={path} token={token} families={context.families}/>}
      {(message||report?.warning)&&<p role="alert" className="drawing-risk">{message||report.warning}</p>}
      {report?.analysis&&!report.ids&&<LessonAnalysis {...{report,onInspect,busy}} onQuestion={setText}/>}
      {report?.ids&&<div role="status">
        <strong className="lesson-result">{report.used_model?'AI 建议':'本机核对'} · 可填 {report.ids.length} 条，仍待核对 {report.remaining} 条</strong>
        {Object.keys(report.conditions).length>0&&<>
          <p>{Object.entries(report.conditions).map(([s,v])=>s+' '+ruleName(v)).join('　·　')}</p>
          <details><summary>核对完整规则</summary>
            {Object.entries(report.conditions).map(([s,v])=><p key={s}>{s} · {v.join('、')}</p>)}
            {report.examples.length>0&&<p>同时核对示范中每个切口两侧的原子和键型。</p>}
          </details>
        </>}
        {report.rule_description&&<p>{report.rule_description}</p>}
        <LessonAnalysis {...{report,onInspect,busy}} onQuestion={setText}/>
        <button type="button" className="text-button" onClick={()=>setResponse(null)}>取消本次建议</button>
        {report.ids.length>0&&<VerifiedPicks context={context} plan={report} onPick={onApply}>
          填入 {report.ids.length} 条</VerifiedPicks>}
      </div>}
    </div>
  </details>
}

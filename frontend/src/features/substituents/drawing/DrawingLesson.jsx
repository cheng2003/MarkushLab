import React, {useState} from 'react'
import {Sparkles} from 'lucide-react'
import {usePreviewRequest} from '../../../services/aiPreview'
import {VerifiedPicks,brief} from './DrawingReview'

function ruleName(words) {
  if(words.some(w=>w.startsWith('仅')))return brief(words)
  if(words.includes('直链亚烷基'))return '直链亚烷基'
  if(words.includes('环及全部外侧取代基'))return (words.includes('含芳环')?'芳环':'环')+'及外侧取代基'
  if(words.includes('饱和碳链'))return '饱和碳链'
  return brief(words)
}

export default function DrawingLesson({path,base,context,examples,canAsk,setBusy,initial,onApply,anchor,back}) {
  const [text,setText]=useState(initial||'')
  const [message,setMessage]=useState('')
  const [response,setResponse]=useState(null)
  const run=usePreviewRequest(setBusy,setMessage)
  const body={...base,example_ids:examples,instruction:text.trim()}
  const token=JSON.stringify(body)
  const report=response?.token===token?response.report:null
  const disabled=!examples.length&&!text.trim()
  function inspect(ai){
    setResponse(null)
    run('正在逐条核对切口和回拼结果…',path+'/learn',{...body,use_model:ai,consent:ai},
      report=>setResponse({token,report}))
  }
  return <details className="drawing-lesson" ref={anchor}>
    <summary>按要求和示范批量拆分{examples.length>0?' · 已示范 '+examples.length+' 条':canAsk?' · 可用 AI':''}</summary>
    <div className="drawing-review">
      {back}
      <p>{examples.length?'手选示范 · '+examples.join('、'):
        '填写要求，或手选拆分方式后勾选要用作示范的编号。'} 只分析未选编号。建议先用本机核对。</p>
      <div className="form-strip">
        <input aria-label="本次批量拆分要求" maxLength={300} value={text}
          placeholder="例如，靠母核的醚氧单列，中间碳链归一段，芳环连同取代基归末段"
          onChange={e=>{setText(e.target.value);setResponse(null);setMessage('')}}/>
        {canAsk&&<button type="button" className="button ai small" disabled={disabled} onClick={()=>inspect(true)}>
          <Sparkles size={15}/>AI 分析</button>}
        <button type="button" className="button secondary small" disabled={disabled} onClick={()=>inspect(false)}>本机核对</button>
      </div>
      {canAsk&&<small>点击 AI 分析会向 WorkBuddy 发送上方文字和匿名片段特征。请勿填写项目机密。</small>}
      {(message||report?.warning)&&<p role="alert" className="drawing-risk">{message||report.warning}</p>}
      {report?.ids&&<div role="status">
        <strong className="lesson-result">{report.used_model?'AI 建议':'本机核对'} · 可填 {report.ids.length} 条，仍待核对 {report.remaining} 条</strong>
        {Object.keys(report.conditions).length>0&&<>
          <p>{Object.entries(report.conditions).map(([s,v])=>s+' '+ruleName(v)).join('　·　')}</p>
          <details><summary>核对完整规则</summary>
            {Object.entries(report.conditions).map(([s,v])=><p key={s}>{s} · {v.join('、')}</p>)}
            {report.examples.length>0&&<p>同时核对示范中每个切口两侧的原子和键型。</p>}
          </details>
        </>}
        {Object.entries(report.reasons).map(([reason,ids])=>
          <details key={reason}><summary>{reason} · {ids.length} 条</summary>{ids.join('、')}</details>)}
        <button type="button" className="text-button" onClick={()=>setResponse(null)}>取消本次建议</button>
        {report.ids.length>0&&<VerifiedPicks context={context} plan={report} onPick={onApply}>
          填入 {report.ids.length} 条</VerifiedPicks>}
      </div>}
    </div>
  </details>
}

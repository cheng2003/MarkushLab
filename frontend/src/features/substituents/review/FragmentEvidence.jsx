import React,{useState} from 'react'
import {structureUrl} from '../../../services/api'
import './fragmentEvidence.css'

function Drawing({value,label,direction}) {
  const [failed,setFailed]=useState(false)
  return <div className="fe-picture">
    <strong>{label}</strong>
    {failed?<div role="alert">绘图失败，请对照原分子核查。
      <button type="button" className="text-button" onClick={()=>setFailed(false)}>重试绘图</button>
    </div>:<img loading="lazy" alt={label+'结构图'} src={structureUrl(value,null,true,0,true)}
      onError={()=>setFailed(true)}/>}
    <small>{direction}</small>
  </div>
}

function Plan({plan,index,line,onChoose}) {
  const {sources,segments}=plan
  const ids=sources.map(s=>s.id)
  const sharedOrigin=sources.every(s=>s.origin===sources[0].origin)?sources[0].origin:null
  const positions=new Map()
  for(const row of sources){
    const key=row.bonds.length?'原图键 '+row.bonds.map(b=>b+1).join('、'):'端点归属，无内部切键'
    if(!positions.has(key))positions.set(key,[])
    positions.get(key).push(row.id)
  }
  return <div data-cut={plan.id} data-sources={JSON.stringify(ids)} className="fe-plan">
    <b>切法 {index+1} · {ids.length} 次{sharedOrigin&&' · '+sharedOrigin}</b>
    <small>切口 {plan.id.slice(0,8)} · 代表编号 {ids[0]}</small>
    <div className="fe-ids">编号 {sources.map(s=>{
      const confirmation=s.manual_confirmation&&((s.confirmed_here?'本版人工确认':'此前人工确认')+
        (s.manual_confirmation.same_value?'，同值重选':''))
      const note=[s.locked?'锁定':'',!sharedOrigin&&s.origin,confirmation,s.centers].filter(Boolean).join(' · ')
      const label=s.id+(note?'（'+note+'）':'')
      return onChoose?<button key={s.line} type="button" className="text-button" aria-current={s.line===line}
        onClick={()=>onChoose(s)}>{label}</button>:<span key={s.line}>{label}</span>
    })}</div>
    <small>{[...positions].map(([key,rows])=>key+(positions.size===1?'':'（'+rows.join('、')+'）')).join('　')}</small>
    <div className="fe-parts">{segments.map(p=><div key={p.site} data-site={p.site}>
      <Drawing value={p.value} label={p.label} direction={p.direction}/>
    </div>)}</div>
  </div>
}

export default function FragmentEvidence({data,keys,line,onChoose,paper=false}) {
  const relevant=f=>!keys||f.keys.some(k=>keys.includes(k))
  const match=r=>line==null||line===r.line
  const items=(data.fragment_sets||[]).filter(f=>relevant(f)&&f.plans.some(p=>p.sources.some(match)))
  const pending=(data.fragment_pending||[]).filter(f=>relevant(f)&&f.sources.some(match))
  const [expanded,setExpanded]=useState(paper)
  if(!items.length&&!pending.length)return null
  return <details className="ws-fragment-evidence" open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)}>
    <summary>完整片段与实际切口 · {items.length} 种 · {items.reduce((n,f)=>n+f.plans.length,0)} 套切法
      {pending.length>0&&' · 有待核对项'}</summary>
    {expanded&&<div className="fe-body">
      <small>按本版实际组合列示全部适用编号。原图键号从 1 开始。{onChoose&&'点击编号可核对原分子。'}</small>
      {items.map(f=><section key={f.reference} data-fragment={f.id}>
        <b>{f.formula_label} · {f.group} · {f.reference}　{f.labels.join('、')}</b>
        <div className="fe-row">
          <Drawing value={f.structure} label="完整片段" direction={f.direction}/>
          <div className={f.plans.length===2&&f.keys.length===2?'fe-pair':undefined}>{f.plans.map((plan,i)=><Plan key={plan.id} {...{plan,line,onChoose}} index={i}/>)}</div>
        </div>
      </section>)}
      {pending.map(f=><p key={f.keys.join(',')} className="v2-warn">{f.formula_label} · {f.group} · {f.labels.join('、')}
       　完整片段或切口待核对。编号 {f.sources.map(s=>s.id).join('、')}，仅保留已知取值。</p>)}
    </div>}
  </details>
}

import React, { useEffect, useState } from 'react'
import { api } from '../../../services/api'
import { Mol } from '../../../components/WorkbenchUi'
import './BatchCutPlans.css'

const types = {position:'按位置',direct:'直连',hydrogen:'取氢',role:'按片段',class:'按各切口两端的环境'}

function Views({path,body,items,onPick,onReview,busy,index=0}) {
  const [state,setState]=useState(null)
  useEffect(()=>{
    const controller=new AbortController()
    api(path+'/illustrate',{method:'POST',body:JSON.parse(body),signal:controller.signal})
      .then(data=>setState({body,data}))
      .catch(error=>{if(!controller.signal.aborted)setState({body,error:error.message})})
    return ()=>controller.abort()
  },[path,body])
  return <div className="cut-previews">
    {items.map(({plan,ids,sample},i)=>{
      const option=plan.options_by_id[sample]
      const view=state?.body===body&&state.data?.[option]
      return <section key={plan.id}>
        <div className="cut-row">
          <strong>{index+i?'乙':'甲'} · {plan.title}</strong>
          {onPick&&<button type="button" disabled={busy} className="button primary small"
            onClick={()=>onPick(plan.id,ids)}>采用{index+i?'乙':'甲'} · {ids.length} 条</button>}
        </div>
        {plan.detail&&<span>{plan.detail}</span>}
        {view?.core?<Mol smiles={view.core} xSites={view.x_sites} alt={view.title} compact monochrome/>:
          view?.image?<img alt={'编号 '+sample+' 的变量归属'} src={view.image}/>:
          <p>{view?.warning||(state?.body===body&&state.error)||'正在定位原分子上的切口…'}</p>}
        <div className="cut-row">
          {items.length===1&&<button type="button" className="text-button" onClick={()=>onReview(sample)}>核对 {sample}</button>}
          {view?.legend?.map(({label,color,text})=><span key={label}><i style={{background:color}}/>{label} · {text}</span>)}
        </div>
        {onPick&&<details><summary>查看适用编号（{ids.length}）</summary>
          <div className="cut-ids">{ids.map(id=><button key={id} type="button" className="text-button"
            onClick={()=>onReview(id)}>{id}</button>)}</div>
        </details>}
      </section>
    })}
  </div>
}

function ChangedCuts({changes,choices,before,path,expectedHead,jobId}) {
  const [selected,setSelected]=useState('')
  const id=changes.includes(selected)?selected:changes[0]
  const options=[before[id],choices.get(id)]
  const items=['常规自动切口','本次选择'].map((title,i)=>({sample:id,
    plan:{id:title,title,options_by_id:{[id]:options[i]}}}))
  return <div>
    <label>与常规切口不同的 {changes.length} 条　查看编号
      <select value={id} onChange={event=>setSelected(event.target.value)}>
        {changes.map(k=><option key={k}>{k}</option>)}
      </select>
    </label>
    <Views path={path} items={items} body={JSON.stringify({expected_head:expectedHead,job_id:jobId,identifier:id,options})}/>
  </div>
}

export default function BatchCutPlans({plans,data,path,expectedHead,jobId,busy,untouched,remaining,choices,
                                        batches,active,redo,available,examples:lessons,anchor,back,onChange,onReview}) {
  const [preferred,setPreferred]=useState([])
  const [show,setShow]=useState('')
  const [byExample,setByExample]=useState(true)
  const candidates=[]
  const seen=new Set()
  for(const plan of plans.values()){
    const ids=Object.keys(plan.options_by_id).filter(untouched)
    if(!ids.length)continue
    const signature=JSON.stringify(ids.map(id=>[id,plan.options_by_id[id]]))
    if(seen.has(signature))continue
    seen.add(signature)
    const matches=lessons.length>0&&lessons.every(([id,key])=>plan.options_by_id[id]===key)
    candidates.push({plan,ids,matches})
  }
  const matching=candidates.filter(c=>c.matches)
  const filtered=byExample&&matching.length?matching:candidates
  const priorities=active.length
    ? ['direct','hydrogen','position','role','class']:['position','role','class','direct','hydrogen']
  filtered.sort((a,b)=>{
    const special=plan=>['direct','hydrogen'].includes(plan.kind)
    const rank=p=>priorities.indexOf(p.kind)
    if(special(a.plan)||special(b.plan))return rank(a.plan)-rank(b.plan)||b.ids.length-a.ids.length
    // Keep comparable near/far rules together when both explain most rows.
    const high=c=>c.ids.length>=remaining.size*0.9
    return high(a)&&high(b)?rank(a.plan)-rank(b.plan):b.ids.length-a.ids.length||rank(a.plan)-rank(b.plan)
  })
  const get=id=>filtered.find(c=>c.plan.id===id)
  const first=get(preferred[0])||filtered[0]
  const other=get(preferred[1])
  const second=other&&other!==first?other:filtered.find(c=>c!==first)
  const overlap=second?first.ids.filter(k=>second.ids.includes(k)):[]
  const different=overlap.filter(k=>first.plan.options_by_id[k]!==second.plan.options_by_id[k])
  const same=overlap.filter(k=>first.plan.options_by_id[k]===second.plan.options_by_id[k])
  const sample=overlap.includes(show)?show:(different[0]||same[0])
  const items=[first,second].filter(Boolean).map(c=>({...c,sample:sample||c.ids[0]}))
  function choose(next,stack=[]) {
    setPreferred([])
    setShow('')
    onChange(next,stack)
  }
  // A manual edit, a linked fragment or another active tool can shrink redo.
  const retry=redo.map(p=>({...p,ids:p.ids.filter(id=>untouched(id)&&
    Object.hasOwn(plans.get(p.strategy)?.options_by_id||{},id))})).filter(p=>p.ids.length)
  const skipped=Object.entries(data.skipped)
  const reopened=Object.keys(data.reopened||{})
  const changes=reopened.filter(id=>available(id)&&choices.has(id)&&choices.get(id)!==data.reopened[id])
  return <section className="cut-plans" aria-label="整批选择切法" ref={anchor} tabIndex={-1}>
    <div className="cut-row">
      <strong>整批选择切法</strong>{back}
      {active.length>1&&<span>合计已选 {active.reduce((sum,item)=>sum+item.ids.length,0)} 条</span>}
      <span>{data.edges.map(pair=>pair.join('–')).join('　')}</span>
      {!!data.inherited_ids.length&&<span>{data.inherited_ids.length} 条可沿用原切口</span>}
      {!!batches.length&&<button className="text-button" type="button" disabled={busy}
        onClick={()=>choose(batches.slice(0,-1),[batches.at(-1),...redo])}>撤销上次批选</button>}
      {!!retry.length&&<button className="text-button" type="button" disabled={busy}
        onClick={()=>choose([...batches,retry[0]],retry.slice(1))}>重做批选</button>}
    </div>
    {!!data.reference_ids?.length&&<details>
      <summary>按拆分前的完整片段比对 {data.reference_ids.length} 条</summary>
      {data.equivalent_ids?.length>0&&<p>以下编号在拆分前有等价连接端，批选沿用未拆分图的参考方向。请核对切口及其他位置。{data.equivalent_ids.join('、')}</p>}
      <div className="cut-ids">{data.reference_ids.map(id=><button key={id} type="button" className="text-button"
        onClick={()=>onReview(id)}>{id}</button>)}</div>
    </details>}
    {!!reopened.length&&<details>
      <summary>常规切口另有可行拆法，需确认 {reopened.length} 条</summary>
      <div className="cut-ids">{reopened.map(id=><button key={id} type="button" className="text-button"
        onClick={()=>onReview(id)}>{id}</button>)}</div>
    </details>}
    {active.map(({strategy,ids},i)=><details key={i}>
      <summary>已选 {ids.length} 条 · {plans.get(strategy).title}</summary>
      <div className="cut-ids">{ids.map(id=><button key={id} type="button" className="text-button"
        onClick={()=>onReview(id)}>{id}</button>)}</div>
    </details>)}
    {!!changes.length&&<ChangedCuts {...{changes,choices,path,expectedHead,jobId}} before={data.reopened}/>}
    {!!matching.length&&<label><input type="checkbox" checked={byExample} onChange={e=>setByExample(e.target.checked)}/>
      只看符合已选示例的切法（{matching.length} 种）</label>}
    {!!lessons.length&&!matching.length&&!!filtered.length&&<span>没有同时符合全部示例的切法，以下方案只处理未选编号。</span>}
    {items.length>0?<React.Fragment>
      <div className="cut-row">
        {overlap.length>0?<span>共同适用 {overlap.length} 条，归属相同 {overlap.length-different.length} 条，
          <b>不同 {different.length} 条</b></span>:second?<span>两种切法适用不同编号，可分别采用</span>:null}
        {overlap.length>0&&items.map(({plan,ids},i)=>ids.length>overlap.length&&
          <span key={plan.id}>仅适用{i?'乙':'甲'} {ids.length-overlap.length} 条</span>)}
        {!!overlap.length&&<label>{different.includes(sample)?'查看差异':'查看相同归属'} <select value={sample}
          onChange={e=>setShow(e.target.value)}>
          {!!different.length&&<optgroup label="归属不同">{different.map(k=><option key={k}>{k}</option>)}</optgroup>}
          {!!same.length&&<optgroup label="归属相同">{same.map(k=><option key={k}>{k}</option>)}</optgroup>}
        </select></label>}
        {sample&&items.length>1&&<button type="button" className="text-button" onClick={()=>onReview(sample)}>核对 {sample}</button>}
        {filtered.length>2&&<details><summary>更多切法（共 {filtered.length} 种）</summary>
          {items.map((item,i)=><label key={i}>更换{i?'乙':'甲'} <select value={item.plan.id}
          onChange={e=>setPreferred(items.map((v,j)=>i===j?e.target.value:v.plan.id))}>
          {priorities.map(kind=>{
            const group=filtered.filter(c=>c.plan.kind===kind)
            return !!group.length&&<optgroup key={kind} label={types[kind]}>
              {group.map(c=><option key={c.plan.id} value={c.plan.id} disabled={c=== (i?first:second)}>
                {c.ids.length} 条 · {c.plan.title} {c.plan.detail}</option>)}
            </optgroup>
          })}
        </select></label>)}
        </details>}
      </div>
      {sample?<Views path={path} busy={busy} items={items} onReview={onReview}
        body={JSON.stringify({expected_head:expectedHead,job_id:jobId,identifier:sample,options:items.map(c=>c.plan.options_by_id[sample])})}
        onPick={(strategy,ids)=>choose([...batches,{strategy,ids}])}/>:
        <div className="cut-previews">{items.map((c,i)=><Views key={c.plan.id} path={path} busy={busy} items={[c]} index={i}
          body={JSON.stringify({expected_head:expectedHead,job_id:jobId,identifier:c.sample,options:[c.plan.options_by_id[c.sample]]})}
          onReview={onReview} onPick={(strategy,ids)=>choose([...batches,{strategy,ids}])}/>)}</div>}
      <span>{data.edges.length?'红色标出变量间的切口或直连键。':'请核对每种连接图及其适用编号。'}批选只填未选编号，单独调整和例外优先。保存前需检查影响。</span>
    </React.Fragment>:remaining.size>0&&<span>剩余编号请逐类核对。</span>}
    {skipped.map(([reason,ids])=><details key={reason}><summary>{reason}（{ids.length} 条）</summary>{ids.join('、')}</details>)}
  </section>
}

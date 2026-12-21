import React,{useEffect,useRef,useState} from 'react'
import {Sparkles} from 'lucide-react'
import {api} from './api'
import './NetworkCheck.css'

const kind = {bridge:'独立连接基',chain:'连续变量',terminal:'末端取代基',detached:'缺少骨架端点',ring:'环内变量',atom:'原子变量'}

export function NetworkCheck({check,active,focus,enabled,path,jobId,expectedHead,retry,failed}) {
  const [advice,setAdvice]=useState(null)
  const [waiting,setWaiting]=useState(false)
  const running=useRef(null)
  useEffect(()=>()=>running.current?.abort(),[])
  async function ask(){
    const controller=new AbortController()
    running.current=controller
    setWaiting(true)
    setAdvice(null)
    try{
      const data=await api(path+'/network',{method:'POST',signal:controller.signal,
        body:{expected_head:expectedHead,job_id:jobId,consent:true}})
      if(controller.signal.aborted)return
      setAdvice(data)
      if(data.steps?.length)focus(data.steps.at(-1).group)
    }catch(error){
      if(!controller.signal.aborted)setAdvice({warning:error.message})
    }finally{
      if(running.current===controller){running.current=null;setWaiting(false)}
    }
  }
  const {groups,blocked}=check
  const chain=groups.filter(g=>g.kind==='chain').length
  const bridges=groups.filter(g=>g.kind==='bridge').length
  const last=advice?.steps?.at(-1)
  const selected=groups[active]
  const bonds={SINGLE:'单键',DOUBLE:'双键',TRIPLE:'三键',AROMATIC:'芳香键'}
  const bondTypes=[...new Set(selected?.ports?.map(p=>bonds[p.order]).filter(Boolean))]
  return <details className="network-check" open={blocked||failed?true:undefined}
      onToggle={e=>{if(!e.currentTarget.open)focus(null)}}>
    <summary>{blocked?'请检查通式连接':'连接检查'} · {check.count+check.x_count} 个变量
      {!!bridges&&<> · {bridges} 个独立连接基</>}{!!chain&&<> · {chain} 组连续变量</>}</summary>
    {blocked&&<p className="drawing-risk" role="alert">{blocked}</p>}
    <div className="network-choices">
      {groups.map((g,i)=><button type="button" className="chip" aria-pressed={active===i}
          key={i} onClick={()=>focus(active===i?null:i)}>
        <strong>{g.labels.join('、')}</strong> {kind[g.kind]}
        {!!g.anchors&&g.kind!=='terminal'&&<> · {g.anchors} 个骨架端</>}{g.aromatic?' · 芳香环':g.ring?' · 环内':''}
      </button>)}
    </div>
    {!!bondTypes.length&&<p className="muted">高亮位置涉及{bondTypes.join('、')}。</p>}
    {check.strategy&&<p>{check.strategy} · 新增唯一解 {check.added||0} 条，保存前请核对归属。</p>}
    {enabled&&<div className="network-advice">
      {waiting?<button type="button" className="text-button" onClick={()=>running.current?.abort()}>正在分析连接，停止等待</button>:
        <button type="button" className="button ai small" onClick={ask}><Sparkles size={14}/>请 AI 核对连接</button>}
      <small>点击仅向 WorkBuddy 发送匿名连接特征和汇总数。原图、结构串、变量名及编号留在本机。</small>
    </div>}
    {advice?.warning&&<p role="status">{advice.warning}</p>}
    {advice?.steps?.map((s,i)=><p key={i} role="status"><strong>{groups[s.group]?.labels.join('、')} · {s.title}</strong>　{s.reason}
      {!!s.tested&&<>　本机抽查 {s.tested} 条，唯一还原 {s.verified} 条，待核对 {s.ambiguous} 条。{advice.unresolved&&<>新增唯一解 {s.added} 条。</>}</>}
      {s.unavailable&&'本次试算未完成，已保留原结果。'}</p>)}
    {advice?.unresolved&&last?.tested&&!last?.retry&&<p>抽查未找到新增拆分，保留原图和未匹配编号。</p>}
    {last?.retry&&retry&&<button type="button" className="button secondary small" onClick={()=>retry(last)}>
      按建议复算未解决项</button>}
  </details>
}

export function PendingList({items,retained,blocked}){
  const groups=new Map()
  for(const item of items){
    const reason=item.reason||'请核对连接方式'
    if(!groups.has(reason))groups.set(reason,[])
    groups.get(reason).push(item.id)
  }
  return <details className="drawing-list">
    <summary>{blocked?'受通式影响的编号':retained?'新式未匹配，沿用原式的编号':'尚无可用拆分方式'}（{items.length}）</summary>
    {[...groups].map(([reason,ids])=><div key={reason}>
      {!blocked&&<p>{reason}</p>}
      <p className="network-ids">{ids.join('、')}</p>
    </div>)}
  </details>
}

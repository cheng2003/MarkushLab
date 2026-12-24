import React,{useEffect,useRef,useState} from 'react'
import {Sparkles} from 'lucide-react'
import {api} from './api'
import {Mol} from './common'
import './NetworkCheck.css'
import {reviewGuide} from './reviewReason'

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
  return <details className="network-check" open={blocked||failed?true:undefined}
      onToggle={e=>{if(!e.currentTarget.open)focus(null)}}>
    <summary>{blocked?'请检查通式连接':'连接检查'} · {check.count+check.x_count} 个变量
      {!!bridges&&<> · {bridges} 个独立连接基</>}{!!chain&&<> · {chain} 组连续变量</>}</summary>
    {blocked&&<p className="drawing-risk" role="alert">{blocked}</p>}
    <div className="network-choices">
      {groups.map((g,i)=><button type="button" className="chip" aria-pressed={active===i}
          key={i} aria-description={kind[g.kind]} onClick={()=>focus(active===i?null:i)}>
        <strong title={kind[g.kind]}>{g.labels.join('、')}</strong>
      </button>)}
    </div>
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

function FailedGroup({group,records,blocked}) {
  const [limit,more]=useState(6)
  const {items,reason,retained}=group
  const guide=reviewGuide(items[0].code)
  return <section>
    {!blocked&&<><strong>{retained?'沿用原分配 · ':''}{guide&&guide[0]+' · '}{reason}（{items.length}）</strong>
      <p>{guide?.[1]||'请对照原始结构检查固定骨架和外接位置。'}</p></>}
    <div className="network-grid">
      {items.slice(0,limit).map(item=>{
        const row=records.get(item.id)
        return <div key={item.id}>
          <b>{item.id}</b><small>原表第 {row?.line} 行</small>
          {row?.key?<Mol compact smiles={row.raw||row.key} alt={'未匹配结构 '+item.id}/>:<small>原表第 {row?.line} 行 · 无可用结构</small>}
          {item.kept?.length>0&&<small>沿用 {item.kept.join('、')}</small>}
        </div>
      })}
    </div>
    {items.length>limit&&<button type="button" className="text-button" onClick={()=>more(limit+12)}>继续查看 · 还有 {items.length-limit} 条</button>}
  </section>
}

export function PendingList({items,retained,blocked,records,summary}){
  const groups=new Map()
  const preserved=new Map(summary?.rows.map(r=>[r.id,r.retained]))
  for(const item of items){
    const reason=item.reason||'暂未定位到具体原因'
    const kept=preserved.get(item.id)
    const key=JSON.stringify([item.code,reason,kept])
    if(!groups.has(key))groups.set(key,{reason,items:[],retained:!!kept?.length})
    groups.get(key).items.push({...item,kept})
  }
  return <details className="drawing-list" open={!blocked}>
    <summary>{blocked?'受通式影响的编号':retained?'新式未匹配，沿用原式的编号':'未匹配的结构与原因'}（{items.length}）</summary>
    {[...groups].map(([key,group])=><FailedGroup key={key} {...{group,records,blocked}}/>)}
  </details>
}

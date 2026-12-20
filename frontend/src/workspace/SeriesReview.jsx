import React from 'react'

const list=ids=>ids.length?ids.join('、'):'无'

export function HistoryLocks({version}){
  const decisions=version?.assignment_decisions||[]
  const locks=version?.structure_locks||[]
  if(!decisions.length&&!locks.length)return null
  return <details className="rv-evidence">
    <summary>当前稿保留 {decisions.length} 条人工决定、{locks.length} 处骨架锁</summary>
    {!!decisions.length&&<p>取值及切口 · {list(decisions.map(d=>d.id))}</p>}
    {locks.map((l,i)=><p key={i}>骨架锁 {i+1} · {list(l.ids)}</p>)}
    <p>这里只能调整本次选区，原稿中的锁继续生效。</p>
  </details>
}

export function TrialStats({current}){
  return <div className="rv-stats">
      <span>唯一还原 <b>{current.matched.length}</b></span>
      <span>待确认 <b>{current.ambiguous.length}</b></span>
      <span>未匹配 <b>{current.unresolved.length-current.deferred.length}</b></span>
      {!!current.deferred.length&&<span>未算完 <b>{current.deferred.length}</b></span>}
    </div>
}

function coreAdvice(current){
  const matched=current.matched.length+current.ambiguous.length
  if(current.unresolved.length===current.deferred.length)return '还有编号未算完，请先查看核算结果。'
  return current.unresolved.length-current.deferred.length>matched
    ? '多数编号未匹配，建议缩小母核选区或更换代表分子。'
    : '可保留当前母核，单独核对未匹配编号。'
}

export function TrialDetails({current,result,parent,inspect,full}){
  const unresolved=current.unresolved.filter(row=>!current.deferred.includes(row.id))
  const groups=new Map()
  for(const row of unresolved){
    if(!groups.has(row.reason))groups.set(row.reason,[])
    groups.get(row.reason).push(row.id)
  }
  return <>
    <details><summary>相对{parent?'上一步':'基准原图'}新增 {current.gained.length}，失去 {current.lost.length} · 查看编号</summary>
      <p>新增 {list(current.gained)}</p><p>失去 {list(current.lost)}</p>
      <p>本图唯一还原 {list(current.matched)}</p>
    </details>
    <details className="rv-evidence"><summary>{unresolved.length>current.matched.length+current.ambiguous.length?'查看未匹配原因与编号':'核对匹配与未匹配编号'}</summary>
      {current.ready_ids.length>8?<details><summary>可进一步核对 {current.ready_ids.length} 条</summary>
        <p>{list(current.ready_ids)}</p></details>:<p>可进一步核对 {current.ready_ids.length} 条 · {list(current.ready_ids)}</p>}
      {!!current.held.length&&<p>保留已有决定或限制 · {list(current.held)}</p>}
      {!!result.locked_ids.length&&<p>涉及原稿骨架锁 · {list(result.locked_ids)}</p>}
      {!!current.ambiguous.length&&<p>拆分方式待确认 {current.ambiguous.length} 条</p>}
      {current.unresolved.filter(r=>current.deferred.includes(r.id)).map(r=><p key={r.id}>{r.id} · {r.reason}</p>)}
      {Array.from(groups,([reason,ids])=><p key={reason}>{reason} · {list(ids)}</p>)}
      {!!unresolved.length&&<p>{coreAdvice(current)}</p>}
      {(unresolved.length>0||current.ambiguous.length>0)&&<>
        <p>点编号定位。{full?'代表图已满，点图外编号会返回列表查看，保留当前选图并清除试算。':'不在图中的编号会加入比较，重新对齐并清除本次试算。'}</p>
        <div className="rv-actions rv-exceptions">{[...current.ambiguous,...unresolved.map(r=>r.id)].map(id=>
          <button className="rv-pill" key={id} onClick={()=>inspect(id)} aria-label={'对照例外 '+id}>{id}</button>)}</div>
      </>}
    </details>
  </>
}

export function IterationReview({current,result,parent,comparison,choose,tip}){
  const path=[tip||current]
  let prior=result.proposals.find(p=>p.id===path[0].parent)
  while(prior&&!path.includes(prior)){
    path.unshift(prior)
    prior=result.proposals.find(p=>p.id===prior.parent)
  }
  const added=current.moves?.filter(m=>!parent?.moves?.some(p=>p.atom===m.atom&&p.kind===m.kind))||[]
  const retry=omit=>comparison.run('extend',false,{selected:current.seed,omit})
  return <>
    {path.length>1&&<div className="rv-trace">
      <small>逐轮还原 · 点数字查看该步</small>
      <div className="rv-actions">{path.map((o,i)=><React.Fragment key={o.id}>
        {!!i&&<span>→</span>}
        <button className="rv-pill" aria-pressed={o===current} onClick={()=>choose(o.id)}
          aria-label={'查看第 '+(i+1)+' 步 · '+o.matched.length+' 条'}>{o.matched.length}</button>
      </React.Fragment>)}</div>
    </div>}
    {result.omit.length>0&&<small>本轮不增加变量的位置 {list(result.omit.map(i=>i+1))}</small>}
    {!!added.length&&<button className="text-button"
      onClick={()=>retry([...new Set([...result.omit,...added.map(m=>m.atom)])])}>跳过本步位置，重算其他差异</button>}
    {current.seed&&current.unresolved.length>0&&!current.moves&&
      <button className="text-button" onClick={()=>retry(result.omit)}>保留此边界，继续分析未匹配编号</button>}
    {result.previous&&current.unresolved.length>0&&!result.proposals.some(o=>o.moves)&&
      <small>本轮未找到可新增的变量位置。{coreAdvice(current)}</small>}
  </>
}

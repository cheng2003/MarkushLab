import React, {useEffect, useState} from 'react'
import {ArrowRight, GitCompareArrows, PencilLine, ScanLine, Sparkles} from 'lucide-react'
import {Busy, Modal, Mol} from '../common'
import {api} from '../api'
import './options.css'

export function useDesignChoice({root,actor,state:{batch,design}}) {
  const key=JSON.stringify(['option',root,actor,batch.id])
  const [option,setOption]=useState(()=>{try{return sessionStorage.getItem(key)||''}catch{return ''}})
  const options=design?.result?.shelf?.options||[]
  return {options,choice:options.find(item=>item.id===option),
    choose:id=>{setOption(id);try{sessionStorage.setItem(key,id)}catch{/* only this view */}}}
}

export function DesignList({workspace,groups,index,setIndex,choices}) {
  const {state:{batch,design}}=workspace
  const {choice,options,choose}=choices
  const assigned=new Set(groups.flatMap(g=>Object.keys(g.assignments)))
  const shelf=design.result.shelf
  return <aside className="v2-panel v2-side ds-list">
    <div className="v2-row"><h3><GitCompareArrows size={16}/> 比较方案</h3><small>共 {1+options.length} 套</small></div>
    <button className="ds-option" aria-pressed={!choice} onClick={()=>choose('')}>
      <b>整套分组 · {groups.length} 组</b>
      {groups[index]&&<Mol compact smiles={groups[index].core} xSites={groups[index].x_sites||+!!groups[index].x1} alt="初始分组"/>}
      <span>已分配 {assigned.size} / {batch.records.length} · 采用后核验</span>
    </button>
    {options.map(item=><button key={item.id} className="ds-option" aria-pressed={item===choice}
      onClick={()=>{setIndex(0);choose(item.id)}}>
      <b>{item.name}</b>
      <Mol compact smiles={item.group.core} xSites={item.group.x_sites} alt={'候选图 '+item.name}/>
      <span>唯一还原 {item.matched.length} / {batch.records.length} · 变量 {item.variables}</span>
      <span>固定重原子 {item.fixed} · 待确认 {item.ambiguous.length}</span>
    </button>)}
    {shelf?.notes.map((note,i)=><small key={i}>{note}</small>)}
    {shelf?.limited&&<small className="v2-warn">部分搜索尚未完成，当前仅显示已算出的候选。</small>}
    <small>切换预览不会替换原稿。</small>
  </aside>
}

function AdvancedSearch({workspace,drawing,locked}) {
  const {root,state:{version}}=workspace
  const id=version.revision.id
  const path=root+'/revisions/'+id+'/total-formula'
  const [job,setJob]=useState(version.total_formula_job)
  const [error,setError]=useState('')
  const [waiting,setWaiting]=useState(false)
  const [result,setResult]=useState(null)
  const [opened,setOpened]=useState(false)
  useEffect(()=>{
    if(!opened||!job?.id)return
    let timer
    const ctl=new AbortController()
    const poll=async()=>{
      try {
        const current=await api(root+'/jobs/'+job.id,{signal:ctl.signal})
        if(current.status==='failed')throw new Error(current.error||'本次搜索未完成。')
        if(current.status==='done'){
          const data=await api(path,{signal:ctl.signal})
          if(!ctl.signal.aborted)setResult(data)
        } else if(!ctl.signal.aborted)timer=setTimeout(poll,1200)
      } catch(e){if(!ctl.signal.aborted)setError(e.message)}
    }
    poll()
    return ()=>{ctl.abort();clearTimeout(timer)}
  },[job?.id,path,opened])
  async function search(){
    setWaiting(true);setError('');setResult(null);setOpened(true)
    try {
      const sent=await api(path+'?deep=true',{method:'POST'})
      setJob({id:sent.job_id})
    } catch(e){setError(e.message)}
    finally{setWaiting(false)}
  }
  return <div className="ds-deep">
    <h3>整稿单一通式</h3>
    {job&&!opened&&<button className="text-button" onClick={()=>setOpened(true)}>查看跨组搜索</button>}
    {opened&&job&&!result&&!error&&<Busy>正在核对跨组方案…</Busy>}
    {error&&<p role="alert">{error}</p>}
    {result&&(result.group?<div>
      <Mol smiles={result.group.core} xSites={result.group.x_sites||+!!result.group.x1} alt="单一通式候选"/>
      <p>{result.preferred?'通过本轮计算，仍请核对取代位置。':result.blocked||'该方案仍需核对结构归属及范围。'}</p>
      <button className="text-button" disabled={locked||!!result.blocked}
        onClick={()=>drawing.current.openFormula(result.group,true)}>带入单一通式重新匹配</button>
    </div>:<p>{result.message||'本轮未找到可采用的单一通式。'}</p>)}
    <button className="button secondary" onClick={search} disabled={locked||waiting||!!(job&&opened&&!result&&!error)}>
      继续深度分析</button>
  </div>
}

export function AutoTools({workspace,groups,index,setIndex,drawing,locked,choices,comparison}) {
  const {busy,compute,adopt,navigate,state:{design,version,batch}}=workspace
  const [confirm,setConfirm]=useState(false)
  const ids=new Set(groups.flatMap(item=>Object.keys(item.assignments)))
  const missing=batch.records.filter(row=>row.problems.length||!ids.has(row.id))
  const {choice}=choices
  const view=choice?.group||groups[index]
  const shelf=design?.result?.shelf
  const facts=choice||shelf?.baseline[index]
  const members=choice?.matched||Object.keys(view?.assignments||{})
  function transfer(){
    const exceptions=choice?[...choice.ambiguous,...choice.unresolved.map(item=>item.id)]:missing.map(r=>r.id)
    const locate=key=>batch.records.find(r=>r.id===key&&!r.problems.length)?.line
    const ordered=[...new Set([members[0],choice?.ambiguous[0],choice?.unresolved[0]?.id,...exceptions,...members].map(locate).filter(Boolean))]
    const lines=ordered.slice(0,Math.min(10,Math.max(3,comparison.count)))
    const transferLines=exceptions.map(locate).filter(Boolean)
    if(!comparison.lock.length&&lines.length)comparison.select(lines,{open:true,transferLines})
    else if(comparison.lock.length)comparison.update({open:true,transferLines})
    navigate({mode:'representative',line:(comparison.lock.length?comparison.lines[0]:lines[0])||workspace.cursor.line})
  }
  return <>
    <h2>{choice?.name||'全自动生成'}</h2>
    {!design&&<><p>比较整套分组、单一通式和保留更多母核的方案。确认前不会改动当前稿。</p>
      <button className="button primary" disabled={busy||!batch.valid} onClick={compute}><Sparkles size={16}/>计算候选通式</button></>}
    {['queued','running'].includes(design?.status)&&<Busy>{design.progress||'正在计算候选…'}</Busy>}
    {design?.status==='failed'&&<><p role="alert">{design.error}</p>
      <button className="button secondary" disabled={busy} onClick={compute}>重新计算</button></>}
    {design?.status==='done'&&<>
      {choice?<><p>{choice.origin}。{choice.reason}</p>
        {choice.matched.length>0&&choice.outside_max!=null&&<small>唯一还原的分子中，母核外平均 {choice.outside_mean} 个重原子，最多 {choice.outside_max} 个。</small>}
        <div className="ds-counts">
          <span>唯一还原 <b>{choice.matched.length}</b></span><span>待确认 <b>{choice.ambiguous.length}</b></span>
          <span>未解决 <b>{choice.unresolved.length}</b></span>
        </div>
        {batch.valid<batch.records.length&&<p>另有 {batch.records.length-batch.valid} 条输入异常。</p>}
        <details open={!!(choice.unresolved.length+choice.ambiguous.length)}>
          <summary>查看编号和未解决原因</summary>
          <div className="ds-issues">
            {choice.unresolved.map(r=><p key={r.id}><b>{r.id}</b> · {r.reason}</p>)}
            <p>切分待确认 · {choice.ambiguous.join('、')||'无'}</p>
            <p>唯一还原 · {choice.matched.join('、')||'无'}</p>
          </div>
        </details>
        <button className="button primary" disabled={locked} onClick={()=>drawing.current.openFormula(view,true)}>试用此方案并匹配整批 <ArrowRight size={15}/></button>
      </>:<>
        <p>原方案按结构系列保留 {groups.length} 组，未分配 {missing.length} 条。采用后再核验整稿。</p>
        {missing.length>0&&<details><summary>查看未分配编号</summary><p>{missing.map(r=>r.id||'第 '+r.line+' 行').join('、')}</p></details>}
        <div className="ds-groups">
          {groups.map((g,i)=><button className="v2-option" aria-pressed={i===index} key={i} onClick={()=>setIndex(i)}>
            <span>{g.name}</span><small>{Object.keys(g.assignments).length} 条</small>
          </button>)}
        </div>
        {!version&&view&&<button className="button primary" disabled={busy} onClick={()=>setConfirm(true)}>采用整套分组</button>}
      </>}
      {view&&<>
        {facts&&<div className="ds-counts"><span>固定重原子 <b>{facts.fixed}</b></span><span>环 <b>{facts.rings}</b></span><span>变量 <b>{facts.variables}</b></span></div>}
        <button className="button secondary" disabled={locked} onClick={()=>drawing.current.openCanvas(null,view)}><PencilLine size={16}/>用此图手动调整</button>
        <button className="button secondary" disabled={busy} onClick={transfer}><ScanLine size={16}/>转到代表分子</button>
        {comparison.lock.length>0&&<small>将保留此前锁定的基准图和选区。</small>}
        {version&&<p>当前稿已保留。预览变更后可另存新版本。</p>}
      </>}
      {!view&&<p>没有可用候选，可改用已有通式或代表分子。</p>}
    </>}
    {version&&<AdvancedSearch key={version.revision.id} {...{workspace,drawing,locked}}/>}
    {confirm&&<Modal title="采用整套分组" onClose={()=>setConfirm(false)} pending={busy}>
      <div className="dialog-form"><p>以本批计算出的全部 {groups.length} 组结构创建首稿并核算。未分配 {missing.length} 条，仍需核对。</p>
        <button className="button primary" disabled={busy} onClick={()=>{setConfirm(false);adopt()}}>创建首稿并核算</button></div>
    </Modal>}
  </>
}

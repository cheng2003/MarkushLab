import React,{useEffect,useState} from 'react'
import {api} from '../api'
import {Mol} from '../common'

export function VariableMap({workspace,group,active,onChoose,monochrome=false}){
  const {root,state:{version}}=workspace
  const index=version.revision.data.groups.findIndex(g=>g.name===group.name)
  const path=root+'/revisions/'+version.revision.id+'/workspace/figures/'+index+'?monochrome='+monochrome
  const [map,setMap]=useState(null)
  useEffect(()=>{
    const controller=new AbortController()
    api(path,{signal:controller.signal}).then(result=>{
      if(!controller.signal.aborted)setMap({...result,path})
    }).catch(()=>{if(!controller.signal.aborted)setMap(null)})
    return ()=>controller.abort()
  },[path])
  if(!map||map.path!==path)return <Mol smiles={group.core} xSites={group.x_sites||Number(!!group.x1)}
    monochrome={monochrome} alt={group.name}/>
  return <svg className="vf-graph" viewBox="0 0 680 410" aria-label={group.name+' 变量位置'}>
    <image width="680" height="410" href={'data:image/svg+xml;base64,'+map.svg}/>
    {map.sites.map(p=><g key={p.key} transform={'translate('+p.x+' '+p.y+')'} className="vf-point"
      aria-label={'定位变量 '+p.label} role="button" tabIndex={0} aria-pressed={active===p.key}
      onClick={()=>onChoose(p.key)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onChoose(p.key)}}}>
      <title>{p.label} · 点击查看取值与来源</title>
      <circle r={p.label.length>3?36:27} strokeWidth="2.5"/>
    </g>)}
  </svg>
}

export function useSavedVariables(workspace,group){
  const [state,setState]=useState(null)
  const [choice,setChoice]=useState('')
  const {root,actor,state:{version,batch}}=workspace
  const url=group&&version?.job.status==='done'?root+'/revisions/'+version.revision.id+'/workspace/variables':''
  useEffect(()=>{
    if(!url)return
    const controller=new AbortController()
    api(url,{signal:controller.signal}).then(data=>{
      if(!controller.signal.aborted)setState({url,columns:data.variables})
    }).catch(()=>{if(!controller.signal.aborted)setState(null)})
    return ()=>controller.abort()
  },[url])
  const columns=state?.url===url?state.columns.filter(c=>c.group===group?.name):[]
  const current=columns.find(c=>c.key===choice)
  function visit(line){
    try {sessionStorage.setItem(JSON.stringify(['writing',actor,root,batch.id])+'.trace',
      JSON.stringify({line,key:current.key,from:version.revision.id,step:"design"}))} catch {/* fall back to the row */}
    workspace.navigate({step:'check',line})
  }
  return {columns,current,setChoice,visit}
}

export function SavedPanel({control}){
  const {columns,current,setChoice,visit}=control
  if(!columns.length)return null
  return <div className="vf-panel">
    <div className="v2-row"><h3>图上变量</h3>{current&&<button className="text-button" onClick={()=>setChoice('')}>收起取值</button>}</div>
    <div className="ws-buttons">{columns.map(c=><button key={c.key} aria-pressed={current===c}
      className="ws-pill" onClick={()=>setChoice(c.key)}>{c.label} · {c.values.length} 种</button>)}</div>
    {current&&<div className="vf-items">{current.values.map((item,i)=><button key={item.id}
      title={'查看编号 '+item.ids.join('、')} onClick={()=>visit(item.lines[0])}>
      {item.text||<Mol smiles={item.value} compact substituent alt={current.label+' 取值 '+(i+1)}/>}
      <small>{item.ids.length} 条来源{item.pending.length?' · 待核对':''}</small>
    </button>)}</div>}
  </div>
}

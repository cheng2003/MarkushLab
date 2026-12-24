import React,{useEffect,useRef,useState} from 'react'
import {api} from '../../../services/api'
import {Mol} from '../../../components/WorkbenchUi'

export function VariableMap({workspace,group,active,onChoose,monochrome=true}){
  const {root,state:{version}}=workspace
  const index=version.revision.data.groups.findIndex(g=>g.name===group.name)
  const path=root+'/revisions/'+version.revision.id+'/workspace/figures/'+index+'?monochrome='+monochrome
  const [map,setMap]=useState(null)
  const [retry,repeat]=useState(0)
  const chosen=Array.isArray(active)?active:[active]
  useEffect(()=>{
    const controller=new AbortController()
    api(path,{signal:controller.signal}).then(result=>{
      if(!controller.signal.aborted)setMap({...result,path})
    }).catch(()=>{if(!controller.signal.aborted)setMap({failed:true,path})})
    return ()=>controller.abort()
  },[path,retry])
  if(map?.path===path&&map.failed)return <span role="alert">变量位置图绘制失败 <button className="text-button" onClick={()=>{setMap(null);repeat(n=>n+1)}}>重试绘图</button></span>
  if(!map||map.path!==path)return <Mol smiles={group.core} xSites={group.x_sites||Number(!!group.x1)}
    monochrome={monochrome} alt={group.name}/>
  return <svg className="vf-graph" viewBox="0 0 680 410" aria-label={group.name+' 变量位置'}>
    <image width="680" height="410" href={'data:image/svg+xml;base64,'+map.svg}
      onError={()=>setMap({path,failed:true})}/>
    {map.sites.filter(p=>chosen.includes(p.key)).map(p=><g key={p.key} pointerEvents="none">
      {p.anchors?.map(([x,y],i)=><g key={i}>
        <line x1={x} x2={p.x} y1={y} y2={p.y} stroke="#109979" opacity=".4" strokeWidth="13"/>
        <circle cx={x} cy={y} r="17" fill="#ffb240" fillOpacity=".52" stroke="#bc6b05" strokeWidth="3"/>
      </g>)}
    </g>)}
    {map.sites.map(p=><g key={p.key} transform={'translate('+p.x+' '+p.y+')'} className="vf-point"
      aria-label={'定位变量 '+p.label} role="button" tabIndex={0} aria-pressed={chosen.includes(p.key)}
      onClick={()=>onChoose(p.key)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onChoose(p.key)}}}>
      <title>{p.label} · 点击查看取值与来源</title>
      <circle r={p.label.length>3?36:27} strokeWidth="2.5"/>
    </g>)}
  </svg>
}

export function useSavedVariables(workspace,group,enabled,locate){
  const [state,setState]=useState(null)
  const {root,actor,state:{version,batch}}=workspace
  const url=enabled&&version?.job.status==='done'?root+'/revisions/'+version.revision.id+'/workspace/variables':''
  const key=JSON.stringify(['figure-site',actor,root,batch.id,version?.revision.id])
  const [selection,setSelection]=useState(null)
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    if(!url)return
    const controller=new AbortController()
    api(url,{signal:controller.signal}).then(data=>{
      if(!controller.signal.aborted)setState({url,data})
    }).catch(e=>{if(!controller.signal.aborted)setState({url,error:e.message})})
    return ()=>controller.abort()
  },[url,retry])
  const response=state?.url===url?state:null
  const data=response?.data
  const columns=data?.variables.filter(c=>c.group===group?.name)||[]
  let choice=selection?.key===key?selection.site:null
  if(choice===null)try{choice=sessionStorage.getItem(key)}catch{}
  const current=columns.find(c=>c.key===choice)
  function setChoice(site){
    setSelection({key,site})
    try{sessionStorage.setItem(key,site)}catch{}
  }
  function visit(line){
    try {sessionStorage.setItem(JSON.stringify(['writing',actor,root,batch.id])+'.trace',
      JSON.stringify({line,key:current.key,from:version.revision.id,step:'design'}))} catch {/* fall back to the row */}
    workspace.navigate({step:'check',line})
  }
  return {columns,current,setChoice,visit,data,url,error:response?.error,retry:()=>setRetry(n=>n+1),
    locate}
}

export function SavedPanel({control,row,onRename,onRules,locked}){
  const {columns,current,setChoice,visit,locate,error,retry}=control
  const list=useRef(null)
  useEffect(()=>{
    const box=list.current
    const item=box?.querySelector('.vf-current')
    if(!item)return
    const bounds=box.getBoundingClientRect()
    const rect=item.getBoundingClientRect()
    if(rect.top<bounds.top||rect.bottom>bounds.bottom)box.scrollTop+=rect.top-bounds.top
  },[row.line,current])
  if(error)return <p role="alert">{error} <button className="text-button" onClick={retry}>重试读取变量</button></p>
  if(!columns.length)return null
  const actual=current?.values.filter(item=>item.lines.includes(row.line))||[]
  return <section className="vf-panel" aria-label="变量与来源">
    <div className="v2-row"><h3>图上变量</h3>{current&&<button className="text-button" onClick={()=>setChoice('')}>收起取值</button>}</div>
    <div className="ws-buttons">{columns.map(c=><button key={c.key} aria-pressed={current===c}
      className="ws-pill" onClick={()=>setChoice(c.key)}>{c.label} · {c.values.length} 种</button>)}</div>
    {current&&<>
      <small>编号 {row.id} · {current.label} {actual.length?'对应下方高亮取值':'暂无已分配取值'}</small>
      <div className="vf-items" ref={list}>{current.values.map((item,i)=><div key={item.id}>
        <button className={'vf-value'+(actual.includes(item)?' vf-current':'')} title={'核对编号 '+item.ids.join('、')}
          onClick={()=>visit(item.lines.includes(row.line)?row.line:item.lines[0])}>
          {item.text}
          {(!item.text||['hydrogen','repeat_zero','single_bond','double_bond','triple_bond'].includes(item.kind))&&<Mol smiles={item.ring?.figure||item.value} compact substituent alt={current.label+' 取值 '+(i+1)}/>}
          <small>核对取值{item.pending.length?' · 待核对':''}</small>
        </button>
        <details><summary>{item.ids.length} 条来源</summary>
          <div className="ws-buttons vf-ids">{item.lines.map((line,j)=><button key={line}
            aria-label={'定位来源 '+item.ids[j]} aria-pressed={line===row.line} onClick={()=>locate(line)}>{item.ids[j]}</button>)}</div>
        </details>
      </div>)}</div>
    </>}
    {!locked&&<div className="ws-buttons">
      {current?.slot.startsWith('R')&&<button className="text-button" onClick={onRename}>变量改名</button>}
      <button className="text-button" onClick={onRules}>设置变量规则</button>
    </div>}
  </section>
}

import React,{useRef,useState} from 'react'
import {ChevronDown,PanelLeft,PanelRight,PencilLine} from 'lucide-react'
import {remember,stored} from './writingOptions'

// Panel preferences belong to this actor and batch, never to the shared draft.
export function useBoard({actor,root,state:{batch,version},cursor}){
  const key=JSON.stringify(['design-board',actor,root,batch.id])
  const [panels,setPanels]=useState(()=>stored(key,{}))
  const [peek,setPeek]=useState(null)
  const [inputs,setInputs]=useState(false)
  const source=version?.revision.id+'-'+cursor.mode
  function toggle(side,hidden=!panels[side]){
    const next={...panels,[side]:hidden}
    setPanels(next)
    remember(key,next)
  }
  return {panels,toggle,inputs,setInputs,peek:peek===source,
    togglePeek:()=>setPeek(peek===source?null:source),
    reset:()=>{setPeek(null);setInputs(false);toggle('right',false)},
    className:'v2-grid'+(panels.left?' hide-left':'')+(panels.right?' hide-right':'')}
}

export function PanelButtons({board}){
  return <>{[['left','左侧清单',PanelLeft],['right','右侧操作区',PanelRight]].map(([side,label,Icon])=>{
    const name=(board.panels[side]?'展开':'收起')+label
    return <button key={side} className="v2-icon vb-toggle" aria-label={name} title={name}
      aria-expanded={!board.panels[side]} onClick={()=>board.toggle(side)}><Icon size={16}/></button>
  })}</>
}

export function FormulaEdit({onEdit,onBlank}){
  const [open,setOpen]=useState(false)
  const toggle=useRef(null)
  return <div className="vb-edit" onBlur={e=>{
    if(!e.currentTarget.contains(e.relatedTarget))setOpen(false)
  }} onKeyDown={e=>{
    if(open&&e.key==='Escape'){
      setOpen(false)
      toggle.current.focus()
    }
  }}>
    <button className="button primary" onClick={()=>{setOpen(false);onEdit()}}>
      <PencilLine size={16}/>编辑当前通式</button>
    <button className="button primary" ref={toggle} aria-label="更多绘制方式" title="更多绘制方式"
      aria-expanded={open} onClick={()=>setOpen(!open)}><ChevronDown size={16}/></button>
    {open&&<button className="button secondary vb-blank"
      onClick={()=>{setOpen(false);onBlank()}}>从空白开始绘制</button>}
  </div>
}

export function DraftTools({workspace,group,locked,onEdit,merge}){
  const {version}=workspace.state
  if(!version)return null
  const groups=version.revision.data.groups
  return <div className="vb-tools">
    {!group&&<span className="v2-meta">当前稿</span>}
    {!!version.structure_locks?.length&&<span className="v2-meta">已锁定 {version.structure_locks.length} 处骨架</span>}
    {onEdit&&<button className="button primary small vb-compact-edit"
      onClick={onEdit}>编辑当前通式</button>}
    <button className="text-button" onClick={()=>workspace.open('rules')}>比较通式方案</button>
    {groups.length>1&&!locked&&<button className="text-button" onClick={merge}>合并通式</button>}
  </div>
}

export function CandidateNote({row,choice,group,groups}){
  if(!group)return null
  const assigned=groups.find(g=>Object.hasOwn(g.assignments,row.id))
  const reason=choice?.unresolved.find(item=>item.id===row.id)?.reason
  const label=choice?choice.matched.includes(row.id)?(choice.equivalent?.includes(row.id)?'自动确定归属':'唯一还原'):
    choice.ambiguous.includes(row.id)?'待选拆分方式':reason||'未匹配':assigned?'分配至 '+assigned.name:'尚未分配'
  return <span>编号 {row.id} · {label}</span>
}

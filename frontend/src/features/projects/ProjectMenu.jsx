import React, {useEffect, useRef, useState} from 'react'
import {ChevronDown, Users, FileText, Trash2, X, Folder, LogOut, Check, RotateCw} from 'lucide-react'
import {api} from '../../services/api'
import ProjectMembers from './ProjectMembers'
import PreviewPermission from './PreviewPermission'
import {Modal} from '../../components/WorkbenchUi'

export function ProjectPicker({projects,project,choose,disabled,adding}){
  const drawer=useRef()
  const search=useRef()
  const [filter,setFilter]=useState(null)
  const shown=filter!==null
  useEffect(()=>{
    if(shown){drawer.current.showModal();search.current.focus()}
  },[shown])
  // Distinguish legacy duplicates and shared projects without changing stored names.
  const key=p=>p.name.normalize().trim().replace(/\s+/gu,' ').toLowerCase()
  const counts=new Map()
  for(const p of projects)counts.set(key(p),(counts.get(key(p))||0)+1)
  const tag=p=>{
    if(counts.get(key(p))===1)return ''
    const peers=projects.filter(q=>key(q)===key(p)&&q.owner===p.owner)
    return [p.owner,peers.length>1?'项目 '+(peers.indexOf(p)+1):''].filter(Boolean).join(' · ')
  }
  const current=projects.find(p=>p.id===project)
  const title=current&&[current.name,tag(current)].filter(Boolean).join(' · ')
  const visible=!shown?[]:projects.filter(p=>
    [p.name,p.owner,tag(p)].some(text=>text?.toLowerCase().includes(filter.trim().toLowerCase())))
  return <>
    <h1 className="pj-name" aria-label={title}>
      <button type="button" className="v2-select" aria-label="切换项目" aria-haspopup="dialog"
        title={title} disabled={disabled} onClick={()=>setFilter('')}>
        <Folder size={16}/><span>{current?.name||'切换项目'}</span>{current&&tag(current)&&<small>{tag(current)}</small>}<ChevronDown size={14}/>
      </button>
    </h1>
    {shown&&<dialog onClose={()=>setFilter(null)} className="pj-drawer" aria-label="切换项目" ref={drawer}
      onClick={e=>{if(e.target===e.currentTarget)drawer.current.close()}}>
      <div className="pj-switch">
        <header><h2>切换项目</h2><small aria-label={'共 '+projects.length+' 个项目'}>{projects.length} 个项目</small>
          <button className="v2-icon" aria-label="关闭" onClick={()=>drawer.current.close()}><X size={17}/></button>
        </header>
        <button className="button secondary" disabled={disabled} onClick={()=>{drawer.current.close();adding()}}>新建项目</button>
        <input ref={search} type="search" aria-label="搜索项目" placeholder={projects.some(p=>p.owner)?'搜索项目名称或创建人':'搜索项目名称'}
          value={filter} onChange={e=>setFilter(e.target.value)}/>
        <div className="pj-directory">{visible.map(p=><button type="button" className="list-link" key={p.id} aria-pressed={p.id===project}
          onClick={()=>{drawer.current.close();choose(p.id)}}>
          <div><b>{p.name}</b><small>{tag(p)||p.owner} {p.can_manage===true?'可管理':p.can_manage===false?'协作成员':''}</small></div>
          {p.id===project&&<Check size={17}/>}
        </button>)}
          {!visible.length&&<p>没有找到匹配项目。</p>}</div>
      </div>
    </dialog>}
  </>
}

export function ProjectMenu({user,project,open,onDelete,onLogout,manager,refresh,refreshing}) {
  const [menu,setMenu]=useState(false)
  const [members,setMembers]=useState(false)
  const [permission, setPermission] = useState(null)
  const [deleting,setDeleting]=useState(false)
  const [busy,setBusy]=useState(false)
  const [problem,setProblem]=useState('')
  const button=useRef()
  function go(kind){setMenu(false);open(kind)}
  async function submit(e){
    e.preventDefault()
    if(!manager||!deleting||busy)return
    setBusy(true);setProblem('')
    try{
      await api('/projects/'+project.id,{method:'DELETE'})
      onDelete(project.id)
    }catch(e){e.status===401?onLogout():setProblem(e.message)}
    finally{setBusy(false)}
  }
  return <>
    <div className="pj-menu" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))setMenu(false)}}
      onKeyDown={e=>{if(e.key==='Escape'){setMenu(false);button.current.focus()}}}>
      <button ref={button} className="v2-plain" aria-expanded={menu} onClick={()=>setMenu(!menu)}>项目管理 <ChevronDown size={14}/></button>
      {menu&&<div className="pj-pop">
        <small>权限 · {manager?(user.admin?'管理员':'项目负责人'):'协作成员'}</small>
        <button onClick={()=>go('materials')}><FileText/>项目资料</button>
        {manager&&<button onClick={()=>{setMenu(false);setMembers(true)}}><Users/>项目成员</button>}
            {manager && user.preview_controls && !user.local_preview && (
              <button
                onClick={() => {
                  setMenu(false)
                  setPermission(project.id)
                }}
              >
                自动预览
              </button>
            )}
        <button disabled={refreshing} onClick={()=>{setMenu(false);refresh()}}><RotateCw/>重新读取项目</button>
        {manager&&<button className="pj-danger" onClick={()=>{setMenu(false);setProblem('');setDeleting(true)}}><Trash2/>删除项目</button>}
      </div>}
    </div>
      {permission === project.id && manager && user.preview_controls && !user.local_preview && (
        <PreviewPermission project={project} onClose={() => setPermission(null)} onLogout={onLogout} />
      )}
    {members&&manager&&<ProjectMembers project={project} onClose={()=>setMembers(false)} onLogout={onLogout}/>}
    {deleting&&manager&&<Modal title="删除项目" pending={busy} onClose={()=>{if(!busy)setDeleting(false)}}>
      <form className="dialog-form" onSubmit={submit}>
        <p>确定删除「{project.name}」？项目将从工作台移除，共享案例将撤回，原始文件和记录仍会保留。</p>
        {problem&&<div role="alert" className="alert error">{problem}</div>}
        <div className="modal-footer">
          <button type="button" className="button secondary" autoFocus disabled={busy} onClick={()=>setDeleting(false)}>取消</button>
          <button className="button destructive" disabled={busy}>确认删除</button>
        </div>
      </form>
    </Modal>}
  </>
}

export function AccountMenu({user,logout,locked}){
  const [shown,setShown]=useState(false)
  const trigger=useRef()
  return <div className="pj-menu" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))setShown(false)}}
    onKeyDown={e=>{if(e.key==='Escape'){setShown(false);trigger.current.focus()}}}>
    <button ref={trigger} aria-label="账户菜单" title={user.username} aria-expanded={shown} onClick={()=>setShown(!shown)}>
      <span className="v2-account">{user.username}</span><ChevronDown size={14}/>
    </button>
    {shown&&<div className="pj-pop">
      <strong>{user.username}</strong>
      <small>{user.local_only?'仅本机计算 · 外部 AI 已关闭':'外部 AI · 仅使用获授权的数据'}</small>
      {!user.local_preview&&<button disabled={locked} onClick={logout}><LogOut/>退出登录</button>}
    </div>}
  </div>
}

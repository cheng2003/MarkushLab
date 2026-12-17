import React, {useEffect, useRef, useState} from 'react'
import {ChevronDown, FileText, History, MessageSquare, Search, Trash2, Users, ClipboardCheck} from 'lucide-react'
import {api} from '../api'
import {Busy, Field, Modal} from '../common'

export function ProjectPicker({projects,project,choose,disabled}){
  const [filter,setFilter]=useState(null)
  const current=projects.find(p=>p.id===project)
  const visible=filter===null?[]:projects.filter(p=>
    [p.name,p.owner].some(text=>text?.toLowerCase().includes(filter.trim().toLowerCase())))
  return <>
    <button type="button" className="v2-select" aria-label="切换项目" aria-haspopup="dialog"
      disabled={disabled} onClick={()=>setFilter('')}>
      <span>{current?.name||'切换项目'}</span><ChevronDown size={15}/>
    </button>
    {filter!==null&&<Modal title="切换项目" onClose={()=>setFilter(null)}>
      <div className="dialog-form">
        <input type="search" autoFocus aria-label="搜索项目" placeholder={projects.some(p=>p.owner)?'搜索项目名称或创建人':'搜索项目名称'}
          value={filter} onChange={e=>setFilter(e.target.value)}/>
        <div className="pj-directory">{visible.map(p=><button type="button" className="list-link" key={p.id} aria-pressed={p.id===project}
          onClick={()=>{setFilter(null);choose(p.id)}}><b>{p.name}</b><small>{p.owner||''} {p.role==='reviewer'?'审核人':''}</small></button>)}
          {!visible.length&&<p>没有找到匹配项目。</p>}</div>
      </div>
    </Modal>}
  </>
}

export function ProjectMenu({user,project,open,onDelete,onLogout,layering,manager,feedback,allowPrior}) {
  const [menu,setMenu]=useState(false)
  const [dialog,setDialog]=useState('')
  const [members,setMembers]=useState(null)
  const [busy,setBusy]=useState(false)
  const [problem,setProblem]=useState('')
  const [notice,setNotice]=useState('')
  const button=useRef()
  const path='/projects/'+project.id
  function show(kind) {
    setMenu(false);setProblem('');setNotice('');setDialog(kind)
  }
  function go(kind){setMenu(false);open(kind)}
  useEffect(()=>{
    if(dialog!=='members')return
    const controller=new AbortController()
    setMembers(null)
    api(path+'/members',{signal:controller.signal}).then(setMembers).catch(e=>{
      if(!controller.signal.aborted) e.status===401?onLogout():setProblem(e.message)
    })
    return ()=>controller.abort()
  },[dialog,path,onLogout])
  async function submit(e){
    e.preventDefault()
    if(busy)return
    const form=e.currentTarget
    setBusy(true);setProblem('');setNotice('')
    try{
      if(dialog==='delete'){
        await api(path,{method:'DELETE'})
        onDelete(project.id)
      }else{
        const values=Object.fromEntries(new FormData(form))
        const body={username:values.username.trim(),role:values.role}
        await api(path+'/members',{method:'PUT',body})
        setMembers(list=>[body,...(list||[]).filter(m=>m.username!==body.username)])
        setNotice('已更新 '+body.username+' 的项目权限。')
        form.reset()
        if(body.username===user.username)window.location.reload()
      }
    }catch(e){e.status===401?onLogout():setProblem(e.message)}
    finally{setBusy(false)}
  }
  return <>
    <div className="pj-menu" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))setMenu(false)}}
      onKeyDown={e=>{if(e.key==='Escape'){setMenu(false);button.current.focus()}}}>
      <button ref={button} className="v2-plain" aria-expanded={menu} onClick={()=>setMenu(!menu)}>项目管理 <ChevronDown size={14}/></button>
      {menu&&<div className="pj-pop">
        <strong>{project.name}</strong>
        <small>{user.username} · {user.admin?'管理员':manager?'IP 审核':'项目编辑'}</small>
        {project.description&&<p>{project.description}</p>}
        <button onClick={()=>go('history')}><History/>全部版本记录</button>
        <button onClick={()=>go('materials')}><FileText/>专利材料与依据</button>
        {layering&&<button onClick={()=>go('opinions')}><ClipboardCheck/>审核意见</button>}
        {allowPrior&&<button onClick={()=>go('prior')}><Search/>现有技术对照</button>}
        {manager&&!user.local_preview&&<button onClick={()=>show('members')}><Users/>项目成员</button>}
        <button onClick={()=>{setMenu(false);feedback()}}><MessageSquare/>意见反馈</button>
        {manager&&<button className="pj-danger" onClick={()=>show('delete')}><Trash2/>删除项目</button>}
      </div>}
    </div>
    {dialog&&<Modal title={{members:'项目成员',delete:'删除项目'}[dialog]}
      pending={busy} onClose={()=>{if(!busy)show('')}}>
      <form className="dialog-form" onSubmit={submit}>
        {dialog==='members'?<>
          <strong>{project.name}</strong>
          <div className="pj-directory">{members?members.map(m=><div key={m.username} className="list-row">
            <span>{m.username}</span><small>{m.role==='reviewer'?'IP 审核':'编辑'}</small>
          </div>):!problem&&<Busy>正在读取成员…</Busy>}</div>
          <Field label="现有账号"><input name="username" required autoFocus/></Field>
          <Field label="项目角色"><select name="role"><option value="editor">编辑</option><option value="reviewer">IP 审核</option></select></Field>
          {notice&&<div role="status" className="alert good">{notice}</div>}
        </>:<p>确定删除「{project.name}」？项目将从工作台移除，共享案例将撤回，原始文件和记录仍会保留。</p>}
        {problem&&<div role="alert" className="alert error">{problem}</div>}
        <div className="modal-footer">
          <button type="button" className="button secondary" autoFocus={dialog==='delete'} disabled={busy} onClick={()=>show('')}>取消</button>
          <button className={'button '+(dialog==='delete'?'destructive':'primary')} disabled={busy||dialog==='members'&&!members}>
            {dialog==='delete'?'确认删除':'保存权限'}</button>
        </div>
      </form>
    </Modal>}
  </>
}

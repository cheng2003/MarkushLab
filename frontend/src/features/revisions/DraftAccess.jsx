import { reviewLabel } from '../../app/workspaceStatus'
import React,{useRef,useState} from 'react'
import {FileText,ChevronDown} from 'lucide-react'
import {draftKey,remember} from '../claims/writing/writingOptions'
import Stage1ClaimPreview from '../claims/ClaimPreview'

// Keep the trigger focusable when its content closes or opens a dialog.
export function MoreActions({children,label='更多操作',side='down',disabled=false}){
  const [shown,setShown]=useState(false)
  const trigger=useRef()
  const close=()=>{setShown(false);trigger.current?.focus({preventScroll:true})}
  return <div className={'ws-more '+side} onBlur={e=>{
    if(!e.currentTarget.contains(e.relatedTarget))setShown(false)
  }} onKeyDown={e=>{
    if(shown&&e.key==='Escape'){e.stopPropagation();close()}
  }}>
    <button type="button" className="button secondary small" ref={trigger}
      disabled={disabled} aria-expanded={shown} onClick={()=>setShown(!shown)}>{label}<ChevronDown size={14}/></button>
    {shown&&<div className="ws-more-panel" onClick={e=>{if(e.target.closest('button:not(:disabled)'))close()}}>
      {children}
    </div>}
  </div>
}

export function DraftAccess({workspace,viewing,onView,onHistory}) {
  const {state:{version,last_calculated:previous},busy,retryCoverage,open}=workspace
  if(!version)return null
  const {revision,job,stage1_draft:draft}=version
  const manual=version.manuscript?.edits>0
  if(revision.stage!==1)return null
  const label=revision.reviewed_at?reviewLabel(revision,job.result)+' · 只读':'基础稿'
  const designing=workspace.cursor.step==='design'
  const adjust=workspace.cursor.step==='check'&&!revision.reviewed_at&&
    <button className="button secondary small" onClick={()=>open('assignments')}>批量调整归属</button>
  const actions=content=><MoreActions label="稿件操作" disabled={busy&&job.status!=='done'} key={workspace.cursor.step}>
    {designing&&<button className="button secondary small" onClick={()=>open('rules')}>当前稿的其他方案</button>}
    {onHistory&&<button className="button secondary small" disabled={busy} onClick={onHistory}>复用历史通式</button>}
    {adjust}
    {draft&&job.status==='done'&&workspace.cursor.step==='scope'&&
      <button onClick={()=>workspace.navigate({step:'document'})}>完整正文与导出</button>}
    {workspace.cursor.step==='scope'&&<button onClick={()=>workspace.navigate({step:'check'})}>返回取代基核对</button>}
    {content}
    <button className="button secondary small" onClick={()=>open('approval')}>稿件审核</button>
  </MoreActions>
  const fallback=workspace.cursor.step!=='document'&&actions(null)
  if(job.status==='failed')return <>
    {fallback}<span className="v2-warn ws-failure" role="alert">{label} · 核算失败{job.error?' · '+job.error:''}</span>
    {job.kind==='coverage'&&job.target===revision.id&&
      <button className="button secondary small" disabled={busy} onClick={retryCoverage}>重试核算</button>}
    {previous&&<button className="text-button" disabled={busy} onClick={()=>open('approval',previous)}>
      查看上次核算稿</button>}
  </>
  if(job.status!=='done'||!draft)return <>{fallback}<span className="v2-meta" role="status">
    {label} · {job.status==='done'?'暂无可预览的正文':'基础稿生成中'+(job.progress?' · '+job.progress:'')}
  </span></>
  const editing=workspace.cursor.step==='document'
  function showEdited(){
    // Opening the edited draft explicitly includes all changed sections and variables.
    const key=draftKey(workspace)+'.'+revision.id
    remember(key+'.parts',null)
    remember(key+'.picks',null)
    workspace.navigate({step:'document'})
  }
  const full=manual&&!editing&&!viewing
  const show=<button className="button secondary small ws-view-draft" aria-pressed={viewing}
    title={full?'显示全部编辑内容，并重置本次导出选择':viewing?'返回工作区':'系统稿不包含人工文字'}
    onClick={full?showEdited:onView}>
    <FileText size={15}/>{viewing?'返回工作区':full?'查看完整编辑稿':'对照系统原稿'}
  </button>
  return <>
    {revision.reviewed_at&&<span className={revision.reviewed_with_differences?'v2-warn':'v2-meta'}>{label}</span>}
    {!editing&&!viewing?actions(<>
      {show}
      {full&&<small>将重置本次导出选择</small>}
    </>):<>{show}{editing&&!viewing&&<button className="text-button" onClick={()=>workspace.navigate({step:'check'})}>返回取代基核对</button>}</>}
  </>
}

export function SystemDraft({workspace,onBack}) {
  const {state:{version,batch},navigate}=workspace
  const {revision,job,stage1_draft:draft}=version
  return <section className="v2-panel ws-system-draft" aria-label="系统草稿">
    <div className="v2-row">
      <div><h2>系统生成稿</h2>
        <p>仅含已保存的结构，最终文字见「正文与导出」。</p>
      </div>
      <button className="button secondary small" onClick={onBack}>返回工作区</button>
      <button className="button primary small" onClick={()=>navigate({step:'document'})}>继续编辑正文</button>
    </div>
    <Stage1ClaimPreview draft={draft} version={version} outcome={job.result} source={batch}
      wordPath={workspace.root+'/revisions/'+revision.id+'/word'}
      alignment={job.result.alignment} issueCount={batch.records.length-batch.valid}
      limitsEnabled={revision.data.write_combination_limits}
      onLocate={(id,line)=>navigate({step:'check',line:line||batch.records.find(row=>row.id===id)?.line||null})}/>
  </section>
}

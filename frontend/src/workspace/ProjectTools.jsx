import React,{Suspense,useCallback,useEffect,useRef,useState} from 'react'
import {ArrowLeft} from 'lucide-react'
import {api,revisionWordUrl,dateTime,shortId,stageName} from '../api'
import {Badge,Busy,Empty,Modal} from '../common'
import StructureTools from '../structures'
import Materials from '../materials'
import Reviews from '../reviews'
import Layering,{DraftDetails} from '../layering'
import PriorArt from '../priorArt'

import {titles} from './ProjectToolNames'
const waiting=j=>['queued','running'].includes(j?.status)
const needsRefresh=data=>data?.jobs.some(waiting)||data?.documents.some(doc=>
  doc.indexing||[doc.status,doc.ocr_status,doc.ai_ocr_status].some(s=>waiting({status:s})))

function VersionList({data,onSelect}){
  const upper=new Set(data.opinions.filter(o=>o.task==='upper_layering').map(o=>o.revision_id))
  return <section className="panel">
    <div className="panel-head">
      <div><h2>项目版本</h2><p>选择一版查看当时的内容。恢复将另存一版并重新核算。</p></div>
    </div>
    {!data.versions.length&&<Empty title="尚无草稿版本"/>}
    {data.versions.map(v=><button key={v.id} className="list-link" disabled={v.stage>1&&!data.layering_enabled}
      onClick={()=>onSelect(v)}>
      <div><strong>{v.title}</strong><small>{stageName[v.stage]} · {shortId(v.id)} · {dateTime(v.created)}
        {v.batch_id!==data.batch?.id?' · 历史批次':''}</small></div>
      <div className="chips">
        {v.id===data.project.head_id&&<Badge tone="good">当前</Badge>}
        {v.reviewed_at&&v.stage===1&&v.validation_status!=='verified'
          ?<Badge tone="warn">已审核 · 请核对差异</Badge>
          :<Badge tone={v.reviewed_at?'good':''}>{v.reviewed_at?'已确认':'待审核'}</Badge>}
        {data.layering_enabled&&upper.has(v.id)&&<Badge tone="good">含分层稿</Badge>}
      </div>
    </button>)}
  </section>
}

function DraftExport({version,root}){
  const {revision,job,layering_draft:draft}=version
  if(waiting(job))return <Busy>正在核算当前稿…</Busy>
  if(!job?.result||!draft?.body?.length)return <div role="alert" className="alert warn">
    {job?.error||'当前版本暂无可导出的正文，请返回分层与范围核对。'}
  </div>
  return <section className="panel layer-workspace">
    <div className="panel-head">
      <div><h2>{revision.title}</h2><p>版本 {shortId(revision.id)} · {revision.reviewed_at?'已审核':'待审核'}</p></div>
      <a className="button primary small" href={revisionWordUrl(root,revision.id)}>导出 Word</a>
    </div>
    <div className="panel-padding"><DraftDetails draft={draft}/></div>
  </section>
}

// Only these tools need opinions, document jobs and the full project history.
// Never substitute the current revision when a requested historical read fails.
export default function ProjectTools({tool,selected,workspace,tools,manager,close,open,refs,setRefs,primary}){
  const {root,state,refresh:sync,onLogout}=workspace
  const project=state.project.id
  const {StructureEditor,EditorErrorBoundary}=tools
  const [data,setData]=useState(null)
  const [snapshot,setSnapshot]=useState(null)
  const [error,setError]=useState('')
  const [message,setMessage]=useState(null)
  const [editing,setEditing]=useState(null)
  const [restore,setRestore]=useState(null)
  const [saving,setSaving]=useState(false)
  const serial=useRef(0)
  const live=useRef(true)
  const view=['materials','history'].includes(tool)?null:selected||state.project.head_id
  const version=snapshot?.revision.id===view?snapshot:null
  const old=selected&&selected!==state.project.head_id
  const read=useCallback(async(reload=false)=>{
    const token=++serial.current
    const valid=()=>token===serial.current&&live.current
    try{
      const next=await api(root)
      if(!valid())return
      if(next.project.id!==project)throw new Error('请重新选择项目。')
      if(next.project.head_id!==state.project.head_id||next.project.batch_id!==state.project.batch_id){
        await sync()
        return
      }
      const meta=next.versions.find(v=>v.id===view)
      if(view&&(!meta||meta.stage!==1&&!next.layering_enabled))throw new Error('无法访问所选版本，请返回项目版本重新选择。')
      const current=view?await api(root+'/revisions/'+view):null
      if(!valid())return
      if(view&&(current.revision.project_id!==project||current.revision.id!==view||current.revision.batch_id!==meta.batch_id))
        throw new Error('稿件与当前项目或输入批次不一致。')
      setData(next);setSnapshot(current);setError('')
      if(reload||current&&!old&&current.revision.reviewed_at!==state.version?.revision.reviewed_at)await sync()
      return next
    }catch(e){
      if(valid()){
        if(e.status===401)onLogout()
        else setError(e.message)
      }
    }
  },[root,project,view,state.project.head_id,state.project.batch_id,state.version?.revision.reviewed_at,old,sync,onLogout])
  useEffect(()=>{
    live.current=true
    read()
    return ()=>{live.current=false;serial.current++}
  },[read])
  useEffect(()=>{
    if(!needsRefresh(data)||error)return
    const timer=setTimeout(()=>read(),1500)
    return ()=>clearTimeout(timer)
  },[data,error,read])
  const refresh=useCallback(()=>read(true),[read])
  const run=useCallback(async(task,success)=>{
    setMessage(null)
    try{
      const result=await task()
      if(success&&live.current)setMessage({type:'good',text:success})
      return result
    }catch(e){
      if(e.status===401)onLogout()
      else if(live.current&&e.name!=='AbortError')setMessage({type:'error',text:e.message})
      return null
    }
  },[onLogout])
  async function saved(result,note){
    if(!live.current)return
    setMessage({type:'good',text:note||'已另存版本 '+shortId(result.revision_id)+'，正在重新核算。'})
    await sync()
  }
  function showVersion(v) {
    open(v.stage===3?'prior':v.stage===2?'layers':'approval',v.id===data.project.head_id?null:v.id)
  }
  function requestRestore(target){
    if(target.batch_id===data.batch?.id&&target.id!==data.project.head_id)
      setRestore({target,expected:data.project.head_id})
  }
  async function confirmRestore(){
    if(saving)return
    setSaving(true)
    try{
      const {target,expected}=restore
      await api(root+'/revisions/'+target.id+'/restore?expected_head='+encodeURIComponent(expected)+(restore.keep?'&keep_text=true':''),{method:'POST'})
      // Keep the dialog pending until navigation targets the restored head.
      await sync(target.stage===1?'check':'scope')
      if(live.current)setRestore(null)
    }catch(e){setRestore(prev=>({...prev,error:e.message}))}
    finally{setSaving(false)}
  }
  const shared={project,data,version,selectedRefs:refs,setSelectedRefs:setRefs,reviewable:manager,run,refresh,
    openEditor:(value,onSave,options)=>setEditing({value,onSave,options}),
    onRestore:requestRestore,
    onStructure:()=>open('approval',selected),
    onLayering:data?.layering_enabled?()=>open('layers',selected):undefined}
  const blocked=!data||data.project.head_id!==state.project.head_id||!!view&&!version
  const task=data?.jobs.find(waiting)
  return <section className="pj-tool" aria-label={titles[tool]}>
    <div className="pj-heading">
      {!primary&&<button className="v2-plain" onClick={close}><ArrowLeft size={16}/>{old?'返回当前稿':'返回工作步骤'}</button>}
      <h2>{titles[tool]}</h2>
      {old&&<Badge tone="warn">查看历史稿 {shortId(selected)}</Badge>}
      {old&&version&&version.revision.batch_id===data?.batch?.id&&
        <button className="button secondary small" onClick={()=>requestRestore(version.revision)}>恢复为此版本</button>}
      {task&&<Busy>{task.progress}</Busy>}
    </div>
    {message&&<div className={'alert '+message.type} role="status">{message.text}</div>}
    {error?<div className="alert error" role="alert">{error}<button className="text-button" onClick={()=>read(true)}>重试</button></div>
    :blocked?<Busy>正在读取项目与版本…</Busy>
    :tool==='history'?<VersionList data={data} onSelect={showVersion}/>
    :tool==='materials'?<Materials {...shared}/>
    :tool==='opinions'?<Reviews {...shared} onMaterials={()=>open('materials')}/>
    :tool==='draft'?<DraftExport {...{version,root}}/>
    :tool==='layers'?<Layering {...shared}/>
    :tool==='prior'?<PriorArt {...shared}/>
    :<div className="stage1-main pj-chemistry"><StructureTools {...shared} mode={tool}
      initialLine={old?null:workspace.cursor?.line} onSaved={saved}/></div>}
    {restore&&<Modal title="恢复历史版本" pending={saving} onClose={()=>{if(!saving)setRestore(null)}}>
      <div className="dialog-form"><p>将 {shortId(restore.target.id)} 的结构和规则恢复为新版本，重新核算。现有版本 {shortId(restore.expected)} 会保留。</p>
        {restore.target.stage===1&&<><p>默认一并恢复该版本的人工正文，保留当前锁定。与新核算结果冲突的文字会单列待核对。</p>
        <label><input type="checkbox" checked={!!restore.keep} onChange={e=>setRestore({...restore,keep:e.target.checked})}/> 改为沿用当前版本的人工正文</label></>}
      {restore.error&&<div role="alert" className="alert error">{restore.error}</div>}
        <div className="modal-footer"><button className="button secondary" disabled={saving} onClick={()=>setRestore(null)}>取消</button>
          <button className="button primary" disabled={saving} onClick={confirmRestore}>确认恢复</button></div>
      </div></Modal>}
    {editing&&<EditorErrorBoundary onClose={()=>setEditing(null)}>
      <Suspense fallback={<Busy>正在加载编辑器…</Busy>}>
        <StructureEditor {...editing.options} value={editing.value} onClose={()=>setEditing(null)}
          onSave={async(value,check)=>{await editing.onSave(value,check);setEditing(current=>current===editing?null:current)}}/>
      </Suspense>
    </EditorErrorBoundary>}
  </section>
}

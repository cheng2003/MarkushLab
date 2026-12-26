import WordLink from '../../components/WordLink'
import {VersionRecord,versionNumber} from '../revisions/VersionRecord'
import {RestoreNotice,canRestore,checkCurrent} from '../revisions/RestoreNotice'
import { reviewLabel } from '../../app/workspaceStatus'
import React,{Suspense,useCallback,useEffect,useRef,useState} from 'react'
import '../claims/writing/writingStages.css'
import {ArrowLeft} from 'lucide-react'
import {api,revisionWordUrl,dateTime} from '../../services/api'
import {Badge,Busy,Empty,Modal} from '../../components/WorkbenchUi'
import {useWorkspaceGuard} from '../../components/useWorkspaceGuard'
import StructureTools from '../formulas/StructureTools'
import Materials from '../documents/Materials'
import Reviews from '../claims/Reviews'
import Layering,{DraftDetails} from '../claims/Layering'
import PriorArt from '../documents/PriorArt'

import {titles} from './projectToolNames'
import {draftNames} from '../../app/StageNavigation'
import {pending as waiting,poll,restoreRevision} from '../../services/workspaceRequests'
const needsRefresh=data=>data?.jobs.some(waiting)||data?.documents.some(doc=>
  doc.indexing||[doc.status,doc.ocr_status,doc.ai_ocr_status].some(s=>waiting({status:s})))

function versionLabel(v,byId){
  const view=v.formula_view
  if(!view?.count)return v.title
  const prev=byId.get(v.parent_id)?.formula_view
  const parts=[prev&&prev.count!==view.count?prev.count+' 式 → '+view.count+' 式':view.count+' 式']
  if(prev){
    const added=view.labels.filter(s=>!prev.labels.includes(s))
    const removed=prev.labels.filter(s=>!view.labels.includes(s))
    if(added.length)parts.push('新增 '+added.join('、'))
    if(removed.length)parts.push('移除 '+removed.join('、'))
  }
  if(parts.length===1&&view.labels.length)parts.push(view.labels.join('、'))
  if(v.stage===1){
    if(v.title&&v.title!=='手绘通式基础稿')parts.push(v.title)
    return parts.join(' · ')
  }
  return v.title+' · '+parts.join(' · ')
}

function versionStamp(v,versions){
  return draftNames[v.stage]+' · '+dateTime(v.created)+' · '+versionNumber(versions,v.id)
}

function VersionList({data,onSelect,filter,actor}){
  const byId=new Map(data.versions.map(v=>[v.id,v]))
  const sources=filter==='sources'
  const versions=sources?data.versions.filter(v=>v.batch_id===data.batch?.id&&v.stage<=2&&v.reviewed_at):
    filter?data.versions.filter(v=>v.stage===filter):data.versions
  const upper=new Set(data.opinions.filter(o=>o.task==='upper_layering').map(o=>o.revision_id))
  return <section className="panel">
    <div className="panel-head">
      <div><h2>{sources?'已确认的对照来源':filter?draftNames[filter]+'历史版本':'项目版本'}</h2>
        <p>{sources?'可直接使用当前已确认的基础稿或分层稿。历史稿先只读查看，恢复为新版本并确认后可用于对照。':
          '历史稿只读。确认恢复后才会另存一版并重新核算。'}</p></div>
    </div>
    {!versions.length&&<Empty title={sources?'当前批次暂无已确认的基础稿或分层稿':filter?'暂无'+draftNames[filter]+'历史版本':'尚无草稿版本'}/>}
    {versions.map(v=><button key={v.id} className="list-link" data-version={v.id} disabled={v.stage===2&&!data.layering_enabled}
      onClick={()=>onSelect(v)}>
      <div><strong>{versionLabel(v,byId)}</strong><small>{versionStamp(v,data.versions)}
        {v.stage===2&&!data.layering_enabled&&' · 当前账号未开放'}
        {v.batch_id!==data.batch?.id?' · 历史批次':''}</small></div>
      <div className="chips">
        {v.id===data.project.head_id&&<Badge tone="good">当前</Badge>}
        <Badge tone={!v.reviewed_at?'':v.stage===1&&(v.reviewed_with_differences||v.validation_status!=='verified')?'warn':'good'}>
          {reviewLabel(v)}
        </Badge>
        <VersionRecord revision={v} versions={data.versions} actor={actor} history/>
        {data.layering_enabled&&upper.has(v.id)&&<Badge tone="good">含分层稿</Badge>}
      </div>
    </button>)}
  </section>
}

function DraftExport({version,root,data,actor}){
  const {revision,job,layering_draft:draft}=version
  if(waiting(job))return <Busy>正在核算当前稿…</Busy>
  if(!job?.result||!draft?.body?.length)return <div role="alert" className="alert warn">
    {job?.error||'当前版本暂无可导出的正文，请返回当前阶段核对草稿。'}
  </div>
  return <section className="panel layer-workspace">
    <div className="panel-head">
      <div><h2>{revision.title}</h2><p>{draftNames[revision.stage]} · {reviewLabel(revision)} · 导出本版完整权利要求及结构图</p><VersionRecord revision={revision} versions={data.versions} actor={actor}/></div>
      <WordLink className="button primary small" href={revisionWordUrl(root,revision.id)}>导出{draftNames[revision.stage]} Word</WordLink>
    </div>
    <div className="panel-padding"><DraftDetails draft={draft}/></div>
  </section>
}

// Only these tools need opinions, document jobs and the full project history.
// Never substitute the current revision when a requested historical read fails.
export default function ProjectTools({evidenceEdits,onEvidenceSaved,tool,group,phase,approvalTarget,previewCache,setProgress,selected,filter,actions,workspace,tools,close,open,refs,setRefs,primary}){
  const {root,state,refresh:sync,onLogout}=workspace
  const project=state.project.id
  const {StructureEditor,EditorErrorBoundary}=tools
  const [data,setData]=useState(null)
  const [snapshot,setSnapshot]=useState(null)
  const [error,setError]=useState('')
  const [message,setMessage]=useState(()=>workspace.decision?.receipt
    ?{type:'good',text:workspace.decision.receipt}:null)
  const [editing,setEditing]=useState(null)
  const [restore,setRestore]=useState(null)
  const [saving,setSaving]=useState(false)
  const [transition,setTransition]=useState(null)
  const serial=useRef(0)
  const live=useRef(true)
  const view=['materials','history'].includes(tool)?null:selected||state.project.head_id
  const active=useWorkspaceGuard(JSON.stringify([root,state.project.batch_id,state.project.head_id,view]))
  const version=snapshot?.revision.id===view?snapshot:null
  const old=selected&&selected!==state.project.head_id
  const read=useCallback(async(reload=false,signal)=>{
    const token=++serial.current
    const valid=()=>token===serial.current&&live.current&&!signal?.aborted
    try{
      const next=await api(root,{signal})
      if(!valid())return
      if(next.project.id!==project)throw new Error('请重新选择项目。')
      if(next.project.head_id!==state.project.head_id||next.project.batch_id!==state.project.batch_id){
        const nextHead=next.versions.find(v=>v.id===next.project.head_id)
        await sync(nextHead?.stage>1&&nextHead.stage!==state.version?.revision.stage?'scope':null)
        return
      }
      const meta=next.versions.find(v=>v.id===view)
      const priorSource=tool==='prior'&&!selected&&meta?.id===next.project.head_id&&meta?.reviewed_at
      if((view&&!meta)||(!next.layering_enabled&&(meta?.stage===2&&!priorSource||tool==='layers'||tool==='opinions')))
        throw new Error('无法访问所选版本，请返回项目版本重新选择。')
      const current=view?await api(root+'/revisions/'+view,{signal}):null
      if(!valid())return
      if(view&&(current.revision.project_id!==project||current.revision.id!==view||current.revision.batch_id!==meta.batch_id||current.revision.stage!==meta.stage))
        throw new Error('稿件与当前项目或输入批次不一致。')
      setData(next);setSnapshot(current);setError('')
      if(reload||current&&!old&&current.revision.reviewed_at!==state.version?.revision.reviewed_at)await sync()
      return next
    }catch(e){
      if(valid()){
        if(e.status===401)onLogout()
        else setError(old?'历史版本加载失败。'+e.message:e.message)
      }
    }
  },[root,project,view,state.project.head_id,state.project.batch_id,state.version?.revision.stage,state.version?.revision.reviewed_at,old,selected,tool,sync,onLogout])
  useEffect(()=>{
    live.current=true
    read()
    return ()=>{live.current=false;serial.current++}
  },[read])
  useEffect(()=>{
    if(!needsRefresh(data)||error)return
    return poll(async signal=>{await read(false,signal)},e=>setError(e.message),{delay:1500})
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
  async function saved(result,note,position){
    if(!live.current)return
    if(position?.action||tool==='rules'){
      workspace.keepReview(result.revision_id,position?.action?{...position,note}:{...position,receipt:note})
    }
    setMessage({type:'good',text:note||'已另存新版本，正在重新核算。'})
    await sync()
  }
  function showVersion(v) {
    if(filter==='sources'&&v.id===data.project.head_id){close();return}
    open(v.stage===3?'prior':v.stage===2?'layers':'approval',v.id===data.project.head_id?null:v.id,v.stage)
  }
  function requestRestore(target){
    if(!error&&canRestore(data,target)&&state.version?.revision.id===data.project.head_id)
      setRestore({target:data.versions.find(item=>item.id===target.id),current:state.version,expected:data.project.head_id})
  }
  // Freeze the old document between the write receipt and a verified read.
  // A retry after a failed read must never issue another restore.
  async function loadHead(receipt){
    setTransition({receipt})
    const ok=await sync(receipt?.step,error=>setTransition({receipt,error:error.message}))
    if(ok&&live.current){
      setTransition(null)
      close()
    }
  }
  async function confirmRestore(){
    if(saving)return
    setSaving(true)
    try{
      const {target,expected}=restore
      if(data.project.head_id!==expected||!canRestore(data,target))throw new Error('当前稿或可用阶段已变化，请重新读取项目。')
      await checkCurrent(root,restore.current)
      if(!active())return
      const saved=await restoreRevision(root,target.id,expected,restore.keep)
      if(!active())return
      setRestore(null)
      await loadHead({id:saved.revision_id,step:target.stage===1?'check':'scope'})
    }catch(e){setRestore(prev=>({...prev,error:e.message}))}
    finally{setSaving(false)}
  }
  const shared={evidenceEdits,onEvidenceSaved,project,data,version,phase,previewCache,setProgress,actor:workspace.actor,modelEnabled:workspace.modelEnabled,
    go:step=>workspace.navigate({step}),selectedRefs:refs,setSelectedRefs:setRefs,run,refresh,
    openEditor:(value,onSave,options)=>setEditing({value,onSave,options}),
    onRestore:!old&&data?.versions.some(v=>v.id===version?.revision.parent_id&&canRestore(data,v))?requestRestore:undefined,
    onStructure:()=>open('approval',selected,version?.revision.stage),
    afterReview:approvalTarget===3&&tool==='approval'&&!selected&&version?.revision.stage<3
      ?()=>{if(active())open('prior')}:undefined,
    onLayering:data?.layering_enabled?()=>{if(active())open('layers',selected)}:undefined}
  const blocked=!data||data.project.head_id!==state.project.head_id||!!view&&!version
  const task=data?.jobs.find(waiting)
  if(transition){
    const {receipt,error}=transition
    if(!error)return <Busy>正在读取当前稿…</Busy>
    return <div className="alert error" role="alert">
      {receipt?'已保存，无需重复保存。':'当前稿加载失败。'}{error}
      <button className="text-button" onClick={()=>loadHead(receipt)}>重试</button>
      {!receipt&&version&&<button className="text-button" onClick={()=>setTransition(null)}>返回已载入版本</button>}
    </div>
  }
  return <section className="pj-tool" aria-label={titles[tool]}>
    <div className="pj-heading">
      {!primary&&<button className="v2-plain" onClick={old?()=>loadHead(null):close}><ArrowLeft size={16}/>{filter==='sources'?'返回对照':old||filter?'返回当前稿':'返回工作步骤'}</button>}
      <h2>{primary?({reference:tool==='layers'?'参考专利与本案依据':'对照材料',analysis:'差异分析',
        scope:tool==='layers'?'分层与上位概括':'修订建议与复核'}[phase]||titles[tool]):tool==='draft'&&version?draftNames[version.revision.stage]+'正文与导出':titles[tool]}</h2>
      {primary&&tool==='layers'&&phase==='scope'&&data?.layering_enabled&&version?.revision.stage===1&&!old&&
        <button className="button secondary small" onClick={()=>{close();workspace.refresh('scope')}}>查看基础稿范围概括</button>}
      {old&&<Badge tone="warn">历史稿 · 只读</Badge>}
      {old&&version?.revision.stage===1&&!error&&<VersionRecord revision={version.revision} versions={data.versions} actor={workspace.actor}/>}
      {old&&version&&!error&&canRestore(data,version.revision)&&
        <button className="button secondary small" onClick={()=>requestRestore(version.revision)}>{version.revision.stage===1?'按此版恢复为新版本':'恢复为此版本'}</button>}
      {actions}
      {task&&<Busy>{task.progress}</Busy>}
    </div>
    {message&&<div className={'alert '+message.type} role="status">{message.text}</div>}
    {error?<div className="alert error" role="alert">{error}<button className="text-button" onClick={()=>read(!old)}>重试</button></div>
    :blocked?<Busy>{old?'正在打开历史稿…':'正在读取项目与版本…'}</Busy>
    :tool==='history'?<VersionList data={data} actor={workspace.actor} filter={filter} onSelect={showVersion}/>
    :tool==='materials'?<Materials {...shared}/>
    :tool==='opinions'?<Reviews {...shared} onMaterials={()=>open('materials')}/>
    :tool==='draft'?<DraftExport {...{version,root,data}} actor={workspace.actor}/>
    :tool==='layers'?<Layering {...shared}/>
    :tool==='prior'?<PriorArt {...shared}/>
    :<div className="stage1-main pj-chemistry"><StructureTools {...shared} mode={tool==='scaffold'?'rules':tool}
      drawingMode={workspace.designMode} actor={workspace.actor}
      direct={['variables','limits'].includes(tool)?{group,close,title:titles[tool]}:null}
      initialLine={old?null:workspace.decision?.line??workspace.cursor?.line} decision={workspace.decision} onSaved={saved}/></div>}
    {restore&&<Modal title="恢复历史版本" pending={saving} onClose={()=>{if(!saving)setRestore(null)}}>
      <div className="dialog-form">
        <RestoreNotice actorLabel={workspace.actorLabel} versions={data.versions} target={restore.target} current={restore.current.revision}/>
        <p>来源「{versionLabel(restore.target,new Map(data.versions.map(v=>[v.id,v])))}」 · {versionStamp(restore.target,data.versions)} · {reviewLabel(restore.target)}</p>
        {restore.target.stage===1&&<><p>拆分示例和排除记录随历史稿恢复，保留当前锁定。默认恢复历史稿的人工正文，冲突文字会单列待核对。</p>
        <label><input type="checkbox" checked={!!restore.keep} onChange={e=>setRestore({...restore,keep:e.target.checked})}/> 改为沿用当前分支基础稿的人工正文</label></>}
      {restore.error&&<div role="alert" className="alert error">{restore.error}</div>}
        <div className="modal-footer"><button className="button secondary" disabled={saving} onClick={()=>setRestore(null)}>取消</button>
          <button className="button primary" disabled={saving} onClick={confirmRestore}>确认恢复</button></div>
      </div></Modal>}
    {editing&&<EditorErrorBoundary onClose={()=>{editing.options?.onCanvasCancel?.();setEditing(null)}}>
      <Suspense fallback={<Busy>正在加载编辑器…</Busy>}>
        <StructureEditor {...editing.options} value={editing.value} onClose={()=>{editing.options?.onCanvasCancel?.();setEditing(null)}}
          onSave={async(value,check)=>{await editing.onSave(value,check);setEditing(current=>current===editing?null:current)}}/>
      </Suspense>
    </EditorErrorBoundary>}
  </section>
}

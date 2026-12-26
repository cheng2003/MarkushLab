import React,{useState} from 'react'
import {Redo2,Undo2} from 'lucide-react'
import {api} from '../../services/api'
import {RestoreNotice,canRestore,checkCurrent} from './RestoreNotice'
import {restoreRevision} from '../../services/workspaceRequests'
import {Modal} from '../../components/WorkbenchUi'
import {useWorkspaceGuard} from '../../components/useWorkspaceGuard'

// Retain logical redo through structure restores, which append real revisions.
// A new edit or a different project head invalidates the forward branch.
export default function RevisionActions({workspace,close}){
  const {root,actor,state:{version,batch,previous},refresh}=workspace
  const head=version.revision.id
  const key=JSON.stringify(['revision-navigation',actor,root,batch.id])
  const active=useWorkspaceGuard(key+':'+head)
  const [action,setAction]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [history,setHistory]=useState(()=>{
    try{return JSON.parse(sessionStorage.getItem(key))}catch{return null}
  })
  const {undo,redo}=history?.head===head?history:{undo:previous||[],redo:[]}
  async function ask(back){
    const target=(back?undo:redo)[0]
    const request={back,target,head,version,batch:batch.id}
    setError('')
    setAction(request)
    try{
      const data=await api(root)
      if(!active())return
      const source=data.versions.find(item=>item.id===target)
      if(data.project.id!==version.revision.project_id||data.project.head_id!==head||
          data.batch?.id!==batch.id||source?.stage!==1||!canRestore(data,source))
        throw new Error('项目或当前稿已变化，请重新读取项目。')
      setAction(prev=>prev===request?{...request,source,versions:data.versions}:prev)
    }catch(e){setAction(prev=>prev===request?{...request,error:e.message}:prev)}
  }
  const changed=action&&(action.head!==head||action.batch!==batch.id)
  async function restore(){
    if(busy||changed||!action?.source||!active())return
    setBusy(true)
    try{
      const {target,back}=action
      await checkCurrent(root,action.version)
      if(!active())return
      const saved=await restoreRevision(root,target,action.head)
      if(!active())return
      const next={head:saved.revision_id,undo:back?undo.slice(1):[head,...undo],redo:back?[head,...redo]:redo.slice(1)}
      setHistory(next)
      try{sessionStorage.setItem(key,JSON.stringify(next))}catch{}
      setAction(null)
      close()
      await refresh('check')
    }catch(e){setError(e.message)}
    finally{setBusy(false)}
  }
  return <>
    {!!undo.length&&<button className="v2-icon" aria-label="撤销上次方案修改" title="撤销上次方案修改" disabled={!undo.length||busy} onClick={()=>ask(true)}><Undo2 size={16}/></button>}
    {!!redo.length&&<button className="v2-icon" aria-label="重做方案修改" title="重做方案修改" disabled={!redo.length||busy} onClick={()=>ask(false)}><Redo2 size={16}/></button>}
    {action&&<Modal title={action.back?'撤销方案修改':'重做方案修改'} pending={busy} onClose={()=>!busy&&setAction(null)}>
      <div className="dialog-form">
        {changed||action.error?<p role="alert" className="field-error">{action.error||'当前稿已变化，请重新核对。'}</p>:
          action.source?<RestoreNotice actorLabel={workspace.actorLabel} versions={action.versions} target={action.source} current={action.version.revision}/>:<p>正在核对项目版本…</p>}
        <p>恢复{action.back?'上一版':'下一版'}的结构、归属和已保存正文，保留当前锁定并重新核验。当前稿仍可在历史中查看。</p>
        {error&&<p role="alert" className="field-error">{error}</p>}
        <div className="modal-footer"><button className="button secondary" disabled={busy} onClick={()=>setAction(null)}>取消</button>
          <button className="button primary" disabled={busy||changed||!action.source} onClick={restore}>{action.back?'确认撤销':'确认重做'}</button></div>
      </div></Modal>}
  </>
}

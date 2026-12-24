import React,{useState} from 'react'
import {Redo2,Undo2} from 'lucide-react'
import {restoreRevision} from '../../services/workspaceRequests'
import {Modal} from '../../components/WorkbenchUi'

// Retain logical redo through structure restores, which append real revisions.
// A new edit or a different project head invalidates the forward branch.
export default function RevisionActions({workspace,close}){
  const {root,actor,state:{version,batch,previous},refresh}=workspace
  const head=version.revision.id
  const key=JSON.stringify(['revision-navigation',actor,root,batch.id])
  const [action,setAction]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [history,setHistory]=useState(()=>{
    try{return JSON.parse(sessionStorage.getItem(key))}catch{return null}
  })
  const {undo,redo}=history?.head===head?history:{undo:previous||[],redo:[]}
  function ask(back){
    setError('')
    setAction({back,target:(back?undo:redo)[0]})
  }
  async function restore(){
    if(busy)return
    setBusy(true)
    try{
      const {target,back}=action
      const saved=await restoreRevision(root,target,head)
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
      <div className="dialog-form"><p>恢复{action.back?'上一版':'下一版'}的结构、归属和已保存正文，保留当前锁定并重新核验。当前稿仍可在历史中查看。</p>
        {error&&<p role="alert" className="field-error">{error}</p>}
        <div className="modal-footer"><button className="button secondary" disabled={busy} onClick={()=>setAction(null)}>取消</button>
          <button className="button primary" disabled={busy} onClick={restore}>{action.back?'确认撤销':'确认重做'}</button></div>
      </div></Modal>}
  </>
}

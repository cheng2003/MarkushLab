import { useEffect, useRef, useState } from 'react'
import { discardTicket } from '../../../services/api'
import { applyConfirmedChange, usePreviewTicket } from '../../revisions/RevisionSave'

// Only for strict changes owned by the current review. Merge candidates each
// mount their own usePreviewTicket so switching the active choice is reversible.
export function useReviewChange(workspace,onClose,previewId) {
  const {root,state:{version},refresh}=workspace
  const revision=version.revision.id
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')
  const pending=useRef(null)
  usePreviewTicket(previewId)
  useEffect(()=>()=>{pending.current=null},[root,revision])

  async function run(message,task) {
    if(busy||pending.current)return
    const request={}
    pending.current=request
    setBusy(message)
    setError('')
    try { await task(()=>pending.current===request) }
    catch(e) { if(pending.current===request)setError(e.message) }
    finally {
      if(pending.current===request){
        pending.current=null
        setBusy('')
      }
    }
  }

  function preview(message,load,accept) {
    return run(message,async current=>{
      const result=await load()
      if(current())return accept(result)
      // A project switch may unmount the dialog before any ticket is rendered.
      discardTicket(result.preview_id)
      for(const item of result.choices||[])discardTicket(item.preview_id)
    })
  }

  function save(id,message,invalidate) {
    return run(message,async current=>{
      if (!await workspace.flushNavigation()) {
        throw new Error('浏览位置未保存，请返回并重新读取项目。')
      }
      if (!current())return
      try { await applyConfirmedChange(root,revision,id) }
      catch(e) {
        if(current()&&e.status===409)invalidate()
        throw e
      }
      if(!current())return
      // Keep the preview modal blocking edits until the new head has been read.
      await refresh('check')
      if(current())onClose()
    })
  }
  function cancel(){if(!busy&&!pending.current)onClose()}
  return {busy,setBusy,error,setError,preview,save,cancel}
}

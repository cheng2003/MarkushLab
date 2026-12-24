import { useLayoutEffect, useRef, useState } from 'react'
import { api, discardTicket } from '../../../services/api'
import { planBlocked, usePreviewTicket } from '../../revisions/RevisionSave'

// A ticket represents one exact submission, including locks, exceptions and
// fragment provenance. A position shortcut can change selection in this event.
export function useDrawingSave({root,path,expectedHead,jobId,ready,onSaved,busy,setBusy,setError,selection}) {
  const [ticket,setTicket] = useState(null)
  const keyFor = picks=>JSON.stringify([path,expectedHead,jobId,picks])
  const key = keyFor(selection)
  const current = useRef(key)
  const running = useRef(false)
  const preview = ticket?.key===key ? ticket.plan : null
  usePreviewTicket(preview?.preview_id)
  const [useLimited,setUseLimited] = useState(false)
  const chosenPlan = useLimited&&preview?.limited ? preview.limited : preview?.strict
  const [saveError,setSaveError] = useState('')
  const [conflict,setConflict] = useState('')
  useLayoutEffect(()=>{
    current.current=key
    setTicket(prev=>prev?.key===key?prev:null)
    return ()=>{current.current=null}
  },[key])

  async function report(error) {
    setError(error.message)
    if(error.status!==409||!root)return
    // Inspect the current head without refreshing away unsaved work.
    try {
      const latest=await api(root+'/workspace')
      if (!current.current) return
      const head=latest.project.head_id
      if(head!==expectedHead||path!==root+'/batches/'+latest.batch?.id+'/drawing'){
        const describe=id=>id?String(id).slice(0,8):'尚未建稿'
        setConflict('本窗口基于 '+describe(expectedHead)+'，项目当前为 '+describe(head)+'。请保留本次选择供对照，重新打开项目后按最新清单和版本重新匹配。')
      }else setConflict('基础稿未变，请重新核验当前选择。')
    } catch {
      setConflict('未能读取最新版本，请检查连接后重新核对。')
    }
  }

  async function check(scopeOption=null, picks=selection) {
    if (busy||running.current) return
    running.current=true
    const requested=keyFor(picks)
    setBusy('正在检查本次改动…')
    setError('')
    setConflict('')
    setSaveError('')
    try {
      const plan = await api(path+'/preview',{method:'POST',body:{
        expected_head:expectedHead, job_id:jobId, ...picks,scope_option:scopeOption,
      }})
      if(requested!==current.current){
        discardTicket(plan.preview_id)
        if(current.current)setError('选择已更改，请重新核验。')
        return
      }
      setUseLimited(false)
      setTicket({key:requested,plan})
    } catch (error) {
      if(current.current)await report(error)
    } finally {
      running.current=false
      if(current.current)setBusy('')
    }
  }

  async function save(direct=false) {
    if (busy||running.current||current.current!==key||
        (direct ? !ready : !preview?.preview_id || !chosenPlan || planBlocked(chosenPlan))) return
    running.current=true
    let committed=false
    setBusy('正在保存整批分配结果…')
    setSaveError('')
    try {
      const response = await api(path+'/apply',{method:'POST',body:{
        expected_head:expectedHead, preview_id:direct?ready:preview.preview_id, confirmed:true,
        choice:!direct&&useLimited?'limited':'strict',
      }})
      // Keep the disabled confirmation visible until the workspace moves to
      // the saved revision. A failed refresh must not resubmit the old ticket.
      committed=true
      if(current.current)await onSaved(response)
      setTicket(null)
    } catch (error) {
      if (committed) {
        setTicket(null)
        setError('已保存，但未能打开新版本。请重新读取项目。')
      } else if (error.status===409 || direct) {
        setTicket(null)
        await report(error)
      } else setSaveError(error.message)
    } finally {
      running.current=false
      if(current.current)setBusy('')
    }
  }

  return {preview,closePreview:()=>setTicket(null),useLimited,setUseLimited,chosenPlan,saveError,conflict,check,save}
}

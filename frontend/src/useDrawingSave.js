import { useState } from 'react'
import { api } from './api'
import { planBlocked, usePreviewTicket } from './Stage1Save'

// Drawing accepts a direct preflight ticket or a choice of strict/limited plans.
// Both commit to the batch drawing endpoint, never the general change endpoint.
export function useDrawingSave({path,expectedHead,jobId,ready,onSaved,busy,setBusy,setError,selection}) {
  const [preview,setPreview] = useState(null)
  usePreviewTicket(preview?.preview_id)
  const [useLimited,setUseLimited] = useState(false)
  const chosenPlan = useLimited&&preview?.limited ? preview.limited : preview?.strict
  const [saveError,setSaveError] = useState('')

  async function check(scopeOption=null, picks=selection) {
    setBusy('正在检查本次改动…')
    setError('')
    setSaveError('')
    try {
      const plan = await api(path+'/preview',{method:'POST',body:{
        expected_head:expectedHead, job_id:jobId, ...picks,scope_option:scopeOption,
      }})
      setUseLimited(false)
      setPreview(plan)
    } catch (error) {
      setError(error.message)
    } finally {
      setBusy('')
    }
  }

  async function save(direct=false) {
    if (busy || (direct ? !ready : !preview || planBlocked(chosenPlan))) return
    setBusy('正在保存整批分配结果…')
    setSaveError('')
    try {
      const response = await api(path+'/apply',{method:'POST',body:{
        expected_head:expectedHead, preview_id:direct?ready:preview.preview_id, confirmed:true,
        choice:!direct&&useLimited?'limited':'strict',
      }})
      await onSaved(response)
    } catch (error) {
      if (error.status===409 || direct) {
        setPreview(null)
        setError(error.message)
      } else setSaveError(error.message)
    } finally {
      setBusy('')
    }
  }

  return {preview,setPreview,useLimited,setUseLimited,chosenPlan,saveError,check,save}
}

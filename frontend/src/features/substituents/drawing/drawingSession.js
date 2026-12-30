import { useEffect, useRef, useState } from 'react'
import { api } from '../../../services/api'
import { sameChoices } from './drawingSelection'
import { prepareAI, previewRequest } from '../../../services/aiPreview'
import { pending, poll, readJob } from '../../../services/workspaceRequests'
import { atomChoices, atomText, groupAtoms } from './drawingInput'
import { usePreviewTicket } from '../../revisions/RevisionSave'

// Older clients used a single manual slot. Keep that URL and key readable.
export const draftUrl = (path,mode,job,includePrevious=false) => {
  const query=new URLSearchParams()
  if(mode&&mode!=='provided')query.set('mode',mode)
  if(job)query.set('candidate',job)
  if(includePrevious)query.set('include_previous','true')
  return path+'/draft'+(query.size?'?'+query:'')
}

export function useDrawingScratch({path,expectedHead,mode,busy,setBusy,setError,onClose}) {
  const [scratch,setScratch] = useState(null)
  const [closing,setClosing] = useState(null)
  const [overwrite,setOverwrite] = useState(null)
  const [stashError,setStashError] = useState('')
  const writing=useRef(null)

  async function saveProgress(state,confirmOverwrite=false) {
    if (busy||writing.current||!scratch||scratch.unavailable) return
    const {draft,fromScratch} = state
    const saved = scratch.draft
    const byId = new Map(draft.individual)
    if (!confirmOverwrite && !fromScratch && saved && (
      saved.job_id!==draft.job_id ||
      (saved.instruction && saved.instruction!==draft.instruction) ||
      (saved.position && saved.position!==draft.position) ||
      (saved.fragment_picks?.length && JSON.stringify(saved.fragment_picks)!==JSON.stringify(draft.fragment_picks)) ||
      (saved.fragment_redo?.length && JSON.stringify(saved.fragment_redo)!==JSON.stringify(draft.fragment_redo)) ||
      (saved.batches?.length && JSON.stringify(saved.batches)!==JSON.stringify(draft.batches)) ||
      (saved.manual_ids?.length && JSON.stringify(saved.manual_ids)!==JSON.stringify(draft.manual_ids)) ||
      (saved.suspended_manual_ids?.length && JSON.stringify(saved.suspended_manual_ids)!==JSON.stringify(draft.suspended_manual_ids)) ||
      (saved.learned_ids?.length && JSON.stringify(saved.learned_ids)!==JSON.stringify(draft.learned_ids)) ||
      saved.individual.some(([id,value])=>byId.get(id)!==value) ||
      saved.excluded_ids.some(id=>!draft.excluded_ids.includes(id)) ||
      saved.undo_ids.some(id=>!draft.undo_ids.includes(id))
    )) {
      setClosing(null)
      setOverwrite(state)
      return
    }
    const controller=new AbortController()
    writing.current=controller
    setOverwrite(null)
    setBusy('正在暂存选择…')
    setError('')
    setStashError('')
    try {
      const saved=await api(draftUrl(path,mode),{method:'POST',signal:controller.signal,body:{...draft,previous_token:scratch.token}})
      if (controller.signal.aborted) return
      const invalid='无法核实暂存回执，当前选择仍在窗口中。请核对暂存后再退出。'
      if(typeof saved?.token!=='string'||!/^[a-f0-9]{32}$/.test(saved.token)||saved.token===scratch.token){
        throw new Error(invalid)
      }
      const current=await api(draftUrl(path,mode),{signal:controller.signal,cache:'no-store'})
      if(controller.signal.aborted)return
      const stored=current?.draft
      if(current?.token!==saved.token||stored?.expected_head!==draft.expected_head||
          stored?.job_id!==draft.job_id||stored?.instruction!==draft.instruction||
          !sameChoices(stored,draft))throw new Error(invalid)
      // Only show counts for this exact scratch. Do not persist structures or choices here.
      try{
        sessionStorage.setItem('drawing-counts:'+draftUrl(path,mode),JSON.stringify({token:saved.token,waiting:state.waiting,count:state.selectedCount}))
      }catch{/* Session storage may be disabled. */}
      onClose()
    } catch (e) {
      if (controller.signal.aborted) return
      if (closing) setStashError(e.message)
      else setError(e.message)
    } finally {
      if(writing.current===controller){
        writing.current=null
        setBusy('')
      }
    }
  }

  useEffect(()=>{
    let active=true
    setScratch(null)
    api(draftUrl(path,mode)).then(saved=>{
      if (active) setScratch(!saved.draft||saved.draft.expected_head===expectedHead?saved:{unavailable:true})
    }).catch(()=>{ if (active) setScratch({unavailable:true}) })
    return ()=>{
      active=false
      writing.current?.abort()
      writing.current=null
    }
  },[path,expectedHead,mode])

  return {scratch,closing,setClosing,overwrite,setOverwrite,stashError,setStashError,saveProgress}
}

export function localSelection(state) {
  return {...state.draft,fromScratch:state.fromScratch,local:true}
}

export const drawingResumeKey = (root,batchId,expectedHead,actor,mode) =>
  JSON.stringify(['drawing',root,batchId,expectedHead,...(actor?[actor]:[]),...(mode&&mode!=='provided'?[mode]:[])])

export function useDrawingMatch({root,batchId,path,expectedHead,autoAdvice,records,selectedFormula,canvas,setBusy,setError,actor,mode}) {
  const [instruction,setInstruction] = useState(selectedFormula?.instruction||'')
  const pendingAdvice = useRef(/** @type {AbortController | null} */ (null))
  // The editor keeps its original submit callback when a preview is rejected.
  // Consume a specific grant synchronously, even if React has not rendered yet.
  const [grant, setGrant] = useState(/** @type {symbol | null} */ (null))
  const activeGrant = useRef(grant)
  const allowAdvice = grant !== null
  /** @param {boolean} enabled */
  function setAllowAdvice(enabled) {
    activeGrant.current = enabled ? Symbol() : null
    setGrant(activeGrant.current)
  }
  useEffect(
    () => () => {
      activeGrant.current = null
      pendingAdvice.current?.abort()
    },
    [],
  )
  const adviceJob=useRef(null)
  // Persist an opaque job reference for this tab. Do not cache structures, free text or transfer consent.
  const resumeKey = drawingResumeKey(root,batchId,expectedHead,actor,mode)
  const [resumeId,setResumeId] = useState(()=>{
    try { return sessionStorage.getItem(resumeKey) } catch { return null }
  })
  const [resuming,setResuming] = useState(false)
  const [restored,setRestored] = useState(null)
  const progress = useRef(null)
  const [previous,setPrevious] = useState(null)
  const [core,setCore] = useState(selectedFormula?.attachment?.template||selectedFormula?.core || '')
  const [positions,setPositions] = useState(selectedFormula?.attachment?.rule||selectedFormula?.positions||null)
  const [atoms,setAtoms] = useState(()=>groupAtoms(selectedFormula))
  const [pins,setPins] = useState(()=>canvas?.pins||[])
  const [jobId,setJobId] = useState(null)
  const [available,setAvailable] = useState(false)
  const [trial,setTrial] = useState(null)
  const [original,setOriginal] = useState(null)
  usePreviewTicket(trial?.report?.preview_id)
  usePreviewTicket(original?.trial?.report?.preview_id)

  useEffect(()=>{
    if (!jobId) return
    return poll(async signal=>{
      const job = await readJob(root,jobId,'stage1_draw',batchId,signal)
      if (signal.aborted) return
      if (pending(job)) return true
      if (job.status!=='done'||!job.result) throw new Error(job.error || '批量提取取代基未完成。')
      const base = {expected_head:expectedHead,job_id:jobId}
      // The server fingerprints the batch, version, base revision and formula in the job.
      // A different job or different preference must not silently inherit option keys.
      const same = !resuming&&previous?.draft.job_id===jobId&&previous.draft.instruction===instruction.trim()
      const task = {jobId,restored:same?localSelection(previous):restored,result:job.result,available,instruction:instruction.trim()}
      const canSuggest = !resuming&&!same&&available&&autoAdvice&&adviceJob.current===jobId
      if (canSuggest&&!task.instruction&&job.result.families.some(f=>f.options.some(o=>o.suggested_ids?.length))) {
        prepareAI('chain')
      }
      setBusy('正在核对取代基和覆盖范围…')
      try {
        task.report = await api(path+'/assist',{method:'POST',signal,body:{...base,instruction:instruction.trim()}})
      } catch (e) {
        if (e.status===409 || e.status===403) throw e
        task.fallback = '自动检查未完成，已保留原始候选。请检查保存影响。'
      }
      if (signal.aborted) return
      const family = task.report?.follow_up
      if (resuming) {
        setPositions(job.result.positions||null)
        setPins(job.result.pins||[])
        setCore(job.result.core)
        setAtoms(atomText(job.result.atom_choices||{}))
      }
      if (canSuggest&&family) {
        const controller = new AbortController()
        pendingAdvice.current = controller
        // Progress can replace the trial object. Only this pending request owns its advice.
        const update = advice=>setTrial(current=>current?.advice?.stop===stop?{...current,advice}:current)
        const stop = ()=>{
          controller.abort()
          update({note:'已停止等待，后续建议不会填入。'})
        }
        const discard = ()=>{controller.abort();update(null)}
        task.advice = {pending:true,stop,discard}
        previewRequest(path+'/compare',{
          ...base, family, selections:task.report.selections, learned_ids:task.report.learned_ids, excluded_ids:job.result.excluded_ids,
          instruction:instruction.trim(),use_model:true,model_mode:'multi',include_structures:false,interpret:true,
        },controller.signal,message=>update({...task.advice,message})).then(reply=>{
          if (!controller.signal.aborted) update({...reply,family})
        }).catch(()=>{
          if (!controller.signal.aborted) update({note:'建议未能取得，保留本机核对结果。'})
        }).finally(()=>{
          if (pendingAdvice.current===controller) pendingAdvice.current=null
        })
      }
      if (same||resuming) setPrevious(null)
      setTrial(task)
      setJobId(null)
      setBusy('')
    },error=>{
      setError(error.message)
      setJobId(null)
      setBusy('')
    },{interval:600})
  },[root,batchId,jobId,available,path,expectedHead,instruction,resuming,autoAdvice,restored,previous])

  function remember() {
    if (trial) setPrevious(progress.current?.changed ? progress.current : null)
    pendingAdvice.current?.abort()
  }

  function recover(draft) {
    pendingAdvice.current?.abort()
    setTrial(null)
    setOriginal(null)
    setResuming(true)
    setRestored(draft)
    setAllowAdvice(false)
    setInstruction(draft.instruction)
    setError('')
    setBusy('正在恢复暂存选择…')
    setJobId(draft.job_id)
  }

  function change(setter,value) {
    remember()
    setOriginal(null)
    setter(value)
    setTrial(null)
    setError('')
  }

  function resume() {
    setResuming(true)
    setAllowAdvice(false)
    setRestored(null)
    setInstruction('')
    setError('')
    setBusy('正在恢复本机预览…')
    setJobId(resumeId)
  }

  async function run(value=core,probe=false,atomText=atoms,pending=pins,fromEditor=false,rule=positions,strategy) {
    remember()
    const consent = !rule && !probe && autoAdvice && allowAdvice && activeGrant.current === grant
    setAllowAdvice(false)
    adviceJob.current=null
    setError('')
    // Keep the previous selections if the canvas submission is rejected.
    if (!fromEditor) setTrial(null)
    setBusy(`正在匹配 ${records.length} 个分子…`)
    try {
      const job = await api(path,{method:'POST',body:{
        core:value.trim(), expected_head:expectedHead, atom_choices:atomChoices(atomText),
        ...(rule?{positions:rule}:{}),
        ...(strategy?{network_strategy:strategy.tool,network_focus:strategy.group}:{}),
        ...(pending?.length?{pins:pending}:{}),
        ...(instruction.trim()?{check_cut_preference:true}:{}),
      }})
      if (!job.job_id) throw new Error('未收到批量提取取代基任务编号，请重新预览。')
      if (fromEditor) setTrial(null)
      setRestored(null)
      setResuming(false)
      // A local probe must not overwrite the original drawing's resume reference.
      if (!probe) {
        setResumeId(job.job_id)
        try { sessionStorage.setItem(resumeKey,job.job_id) } catch { /* storage is optional */ }
      }
      setAvailable(!!job.ai_available)
      if (consent&&job.ai_available) {
        adviceJob.current=job.job_id
        if (instruction.trim()) prepareAI('chain')
      }
      setJobId(job.job_id)
      return job.job_id
    } catch (error) {
      setBusy('')
      if (fromEditor) throw error
      setError(error.message)
    }
  }

  return {core,setCore,atoms,setAtoms,pins,setPins,positions,setPositions,instruction,setInstruction,allowAdvice,setAllowAdvice,
    jobId,cancelMatch:()=>setJobId(null),progress,trial,setTrial,previous,original,setOriginal,
    run,change,resumeId,resume,recover}
}

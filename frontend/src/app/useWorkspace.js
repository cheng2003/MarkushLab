import {useCallback, useEffect, useRef, useState} from 'react'
import {api} from '../services/api'
import {useWorkspaceGuard} from '../components/useWorkspaceGuard'
import {pending,poll,readJob} from '../services/workspaceRequests'
import {activeGoal,designView,needsSingleSearch} from '../features/formulas/design/designGoals'

// A reload can interrupt the last queued cursor write. Keep only navigation
// fields in this tab, and never replay them over a different draft or position.
const samePosition=(a,b)=>a&&b&&a.line===b.line&&a.mode===b.mode&&a.step===b.step
function savePosition(key,next,generation,sent){
  try{
    if(next)sessionStorage.setItem(key,JSON.stringify({next,generation,sent}))
    else sessionStorage.removeItem(key)
  }catch{/* The server cursor still works when storage is unavailable. */}
}
function recoverPosition(key,server,batch){
  let pending
  try{pending=JSON.parse(sessionStorage.getItem(key))}catch{return}
  if(!pending)return
  savePosition(key,null)
  const {next,generation,sent}=pending
  if(!server||next?.batch!==server.batch||next.expected_head!==server.expected_head||samePosition(next,server))return
  if(generation!==server.generation&&!(generation+1===server.generation&&samePosition(sent,server)))return
  const {mode,step,line}=next
  if(!['provided','representative','auto'].includes(mode)||!['import','design','check','scope','document'].includes(step))return
  if(line!==null&&!batch.records.some(row=>row.line===line))return
  return {mode,step,line}
}

// Project components are keyed by project.
// A position is per actor and batch. It cannot select a different shared revision.
export function useWorkspace(id, onLogout, actor) {
  const root = '/projects/'+id
  const active=useWorkspaceGuard(root)
  const slotKey=batch=>JSON.stringify(['design-target',actor,id,batch])
  const [state, setState] = useState(null)
  const [cursor, setCursor] = useState(null)
  const [problem, setProblem] = useState('')
  const [savedDrawing,setSavedDrawing]=useState(null)
  const [busy, setBusy] = useState(false)
  const writes = useRef(Promise.resolve())
  const generation = useRef(0)
  const request = useRef(0)
  const current = useRef(null)
  const sending = useRef(null)
  const positionKey=JSON.stringify(['pending-cursor',actor,id])
  const conflicted = useRef(false)
  const continueSearch=useRef(null)
  // Only retain the latest manuscript for this mounted project. A workspace
  // refresh changes readSerial even when a decision leaves the head unchanged.
  const manuscript=useRef(null)
  useEffect(()=>{
    const invalidate=()=>{manuscript.current=null}
    document.addEventListener('visibilitychange',invalidate)
    window.addEventListener('pageshow',invalidate)
    return ()=>{
      document.removeEventListener('visibilitychange',invalidate)
      window.removeEventListener('pageshow',invalidate)
      invalidate()
    }
  },[root,actor])

  const report = useCallback(error => {
    if (!active()) return
    if (error.status===401) onLogout()
    else setProblem(error.message)
  },[onLogout,active])

  const navigate = useCallback(change => {
    if (!active() || !current.current || conflicted.current) return
    const next = {...current.current,...change}
    // Reopening the current step after a save must not race the first
    // filtered row selection (or a reload) with a redundant generation.
    if (generation.current && samePosition(next,current.current)) return
    current.current = next
    setCursor(next)
    savePosition(positionKey,next,generation.current,sending.current)
    // Serialize fast row changes, including a page change immediately after a click.
    writes.current = writes.current.then(async()=>{
      if (!active() || conflicted.current) return
      const {batch, ...body} = next
      const base=generation.current
      sending.current=next
      savePosition(positionKey,current.current,base,next)
      try{
        const result=await api(root+'/batches/'+batch+'/workspace/cursor',{
          method:'PUT',body:{...body,generation:base}
        })
        generation.current=result.generation
      }catch(error){
        if(!active()||error.status!==409)throw error
        // The original request may have finished just after a reload read.
        // Accept an identical write only. Never retry over another tab's choice.
        const latest=await api(root+'/workspace')
        if(latest.batch?.id!==batch||latest.project.head_id!==next.expected_head||
          latest.cursor?.generation!==base+1||!samePosition(latest.cursor,next))throw error
        generation.current=latest.cursor.generation
      }finally{
        sending.current=null
      }
      if(active()&&current.current===next)savePosition(positionKey,null)
    }).catch(error=>{
      if(!active())return
      conflicted.current = true
      // A browser may reject the fetch while unloading this page, even
      // before the new document reads the pending selection.
      if(error.status)savePosition(positionKey,null)
      report(error)
    })
  },[root,positionKey,report,active])

  const refresh = useCallback(async (step=null,onFailure,receipt=null) => {
    const serial = ++request.current
    const pendingWrites = writes.current
    const valid=()=>active()&&serial===request.current
    try {
      await pendingWrites
      if (!valid()) return
      const data = await api(root+'/workspace')
      if (!valid()) return
      const head = data.project.head_id
      const version = head ? await api(root+'/revisions/'+head) : null
      if (!valid()) return
      if (data.project.id!==id || (head && (version.revision.id!==head ||
          version.revision.project_id!==id || version.revision.batch_id!==data.batch.id))) {
        throw new Error('版本与当前项目不一致，请刷新。')
      }
      const next = data.cursor && {...data.cursor, batch:data.batch.id, expected_head:head}
      // Pick a landing step only at load. A first visit can still navigate before
      // the server has acknowledged the user's first saved position.
      if (next?.generation===0 && version?.revision.stage>1) next.step='scope'
      if(next?.step==='scope'&&version?.revision.stage===1&&!data.layering_enabled)next.step='check'
      // A refresh can finish after a newer step has already been saved.
      // Keep that cursor and its generation together, only for the same draft.
      const moved = pendingWrites!==writes.current && current.current &&
        current.current.batch===data.batch?.id && current.current.expected_head===head
      const recovered=!receipt&&!current.current&&!step&&recoverPosition(positionKey,next,data.batch)
      if(!moved&&conflicted.current)savePosition(positionKey,null)
      // On retry only change the local view. Never replay apply or write a cursor for another revision.
      if(receipt?.retry&&next&&head===receipt.revision)next.step=receipt.step
      if (!moved) {
        generation.current = next?.generation || 0
        current.current = next
        conflicted.current = false
        setCursor(next)
      }
      let slot='single'
      try {slot=activeGoal(sessionStorage.getItem(slotKey(data.batch?.id)))}
      catch{/* The default stays available without browser storage. */}
      const {design,design_runs,...rest}=data
      setState({...rest,version,readSerial:serial,slot,designs:{balanced:design,...design_runs}})
      setSavedDrawing(null)
      setProblem(receipt&&head!==receipt.revision?'新版本已提交，当前稿已再次变更，请核对版本记录。':'')
      if(recovered?.step==='scope'&&version?.revision.stage===1&&!data.layering_enabled)recovered.step='check'
      if (recovered) navigate(recovered)
      else if (step&&!moved&&(!receipt||head===receipt.revision)) navigate({step:step==='scope'&&version?.revision.stage===1&&!data.layering_enabled?'check':step})
      return true
    } catch(error) {
      if (!valid())return
      if(error.status!==401&&receipt){
        // An older poll can still fail. Its error must not replace this receipt.
        setSavedDrawing({...receipt,readError:error.message})
      }else if(error.status!==401&&onFailure)onFailure(error)
      else report(error)
    }
  },[root,id,actor,positionKey,navigate,report,active])

  useEffect(()=>{
    if(!id)return
    refresh()
    return () => { request.current++ }
  },[id,refresh])

  // Poll just the jobs, not the whole project. Do not replace an open drawing
  // or rewind the current position when a background candidate arrives.
  const slot=state?.slot
  const view=state&&designView(slot,state.designs)
  const {design,source,running}=view||{}
  const designId=running?state.designs[running].id:null
  const coverageId = pending(state?.version?.job) ? state.version.job.id : null
  const totalId=pending(state?.version?.total_formula_job)?state.version.total_formula_job.id:null
  const batchId=state?.batch?.id
  const head=state?.project.head_id
  // The original auto-draft job is separate from the user's design trials.
  // Refresh only its notice, never the cursor, drawing, or active trial.
  const initial=state?.draft_in_progress
  const draftId=!head&&pending(initial)&&initial.kind==='scaffolds'&&initial.target===batchId?initial.id:null
  const serial=state?.readSerial
  useEffect(()=>{
    if(!draftId)return
    return poll(async signal=>{
      const job=await readJob(root,draftId,'scaffolds',batchId,signal)
      if(signal.aborted||!active())return false
      if(pending(job))return true
      const handoff=job.status==='done'&&job.draft_pending===true?{...job,result:null}:null
      setState(prev=>prev?.readSerial===serial&&!prev.project.head_id&&prev.batch?.id===batchId&&
        prev.draft_in_progress?.id===draftId?{...prev,draft_in_progress:null,draft_pending:handoff}:prev)
      return false
    },report,{delay:350})
  },[root,draftId,batchId,serial,report,active])
  useEffect(()=>{
    if (!designId&&!coverageId&&!totalId) return
    const matches=prev=>prev?.batch?.id===batchId&&prev?.project.head_id===head
    return poll(async signal=>{
      const jobs=[[designId,'scaffolds',batchId],[coverageId,'coverage',head],[totalId,'total_formula',head]]
      for(const [id,kind,target] of jobs){
        if(!id)continue
        const job=await readJob(root,id,kind,target,signal)
        if(signal.aborted)return
        if(kind==='scaffolds'){
          setState(prev=>matches(prev)&&prev.designs[running]?.id===id?
            {...prev,designs:{...prev.designs,[running]:job}}:prev)
        }else if(kind==='coverage'&&pending(job)){
          setState(prev=>matches(prev)&&prev.version?.job?.id===id&&prev.version.job.progress!==job.progress
            ?{...prev,version:{...prev.version,job:{...prev.version.job,progress:job.progress}}}:prev)
        }else if(!pending(job)){
          const version=await api(root+'/revisions/'+head,{signal})
          if(signal.aborted)return
          if(version.revision.id!==head||version.revision.batch_id!==batchId||
             version.revision.project_id!==state?.project.id)throw new Error('项目版本已更新，请重新读取。')
          const field=kind==='coverage'?'job':'total_formula_job'
          setState(prev=>matches(prev)&&prev.version?.[field]?.id===id?{...prev,version}:prev)
          return false
        }
      }
      return true
    },report,{delay:350})
  },[root,slot,running,designId,coverageId,totalId,batchId,head,state?.project.id,state?.readSerial,report])

  // Writes that create a revision must not overtake a pending row selection.
  // The old head would then be rejected and refresh would return to another row.
  async function flushNavigation() {
    await writes.current
    return active()&&!conflicted.current
  }

  async function run(task) {
    if (busy || conflicted.current) return
    setBusy(true)
    setProblem('')
    try {
      if (await flushNavigation()) await task()
    } catch(error) {report(error)}
    finally {setBusy(false)}
  }

  const noteManuscript=useCallback(view=>{
    const edits=view.blocks.filter(b=>b.manual||b.conflict).length+view.orphans.length
    setState(prev=>{
      const version=prev?.version
      if(version?.revision.id!==view.revision||version.manuscript?.serial>view.serial||
        version.manuscript?.serial===view.serial&&version.manuscript.edits===edits)return prev
      return {...prev,version:{...version,manuscript:{serial:view.serial,edits}}}
    })
  },[])
  const base = root+'/batches/'+state?.batch?.id
  function retryCoverage() {
    const job=state.version?.job
    if(job?.status!=='failed'||job.kind!=='coverage'||job.target!==head)return
    return run(async()=>{
      await api(root+'/jobs/'+job.id+'/retry',{method:'POST'})
      await refresh()
    })
  }
  function switchDesign(next){
    continueSearch.current=null
    try{sessionStorage.setItem(slotKey(batchId),next)}catch{/* tab only */}
    setState(prev=>prev?.batch?.id===batchId?{...prev,slot:next}:prev)
  }
  function compute(target='balanced') {
    const job=state.designs[target]?.legacy?null:state.designs[target]
    if(target==='extended'&&slot!==target)switchDesign(target)
    if(job&&job.status!=='failed')return
    return run(async()=>{
      const extended=target==='extended'
      const body={goal:extended?'single':target,intensity:extended?'extended':'standard',expected_head:head}
      const result=job?await api(root+'/jobs/'+job.id+'/retry',{method:'POST'}):
        await api(base+'/design-runs',{method:'POST',body})
      if(!active())return
      const next=await readJob(root,result.job_id,'scaffolds',batchId)
      // Only a user-initiated single-formula run can request a second pass.
      // A refresh, old result or a change of goal never starts a calculation.
      if(target==='balanced'&&slot==='single'&&(!state.designs.single||state.designs.single.legacy))
        continueSearch.current={id:next.id,batchId,head,serial:state.readSerial}
      setState(prev=>prev?.batch?.id===batchId&&prev.project.head_id===head&&prev.readSerial===state.readSerial?
        {...prev,designs:{...prev.designs,[target]:next}}:prev)
    })
  }
  useEffect(()=>{
    const intent=continueSearch.current
    const first=state?.designs.balanced
    if(!intent||busy||pending(first))return
    continueSearch.current=null
    if(slot==='single'&&intent.id===first?.id&&intent.head===head&&intent.batchId===batchId&&
        intent.serial===state.readSerial&&(!state.designs.single||state.designs.single.legacy)&&needsSingleSearch(first))compute('single')
  },[state?.designs,slot,busy,head,batchId,state?.readSerial])

  // A deep search changes one job, never the editor position or project cursor.
  function trackFormula(id,previous){
    setState(prev=>{
      if(prev?.project.head_id!==head||prev?.batch?.id!==batchId||
         prev.version?.total_formula_job?.id!==previous)return prev
      const task={id,kind:'total_formula',target:head,status:'queued'}
      return {...prev,version:{...prev.version,total_formula_job:task}}
    })
  }
  function adopt(jobId) {
    if(!jobId||design?.id!==jobId||design.status!=='done'||slot!=='series'||!['balanced','series'].includes(source))return
    return run(async()=>{
      await api(base+'/design-runs/adopt',{method:'POST',body:{job_id:jobId,goal:source,confirmed:true}})
      await refresh('check')
    })
  }
  function afterDrawing(result,options){
    const step=options?.openDocument?'document':'check'
    return refresh(step,null,result?.revision_id?{revision:result.revision_id,step}:null)
  }
  function retryDrawing(){
    return refresh(null,null,{...savedDrawing,retry:true})
  }
  return {root,manuscript,savedDrawing,afterDrawing,retryDrawing,state:state&&{...state,...view},cursor,problem,busy,draftId,navigate,flushNavigation,refresh,noteManuscript,adopt,compute,switchDesign,trackFormula,retryCoverage}
}

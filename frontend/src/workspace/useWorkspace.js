import {useCallback, useEffect, useRef, useState} from 'react'
import {api} from '../api'

const pending = job => ['queued','running'].includes(job?.status)

// Project components are keyed by project. Only opaque IDs are kept in the tab.
// A position is per actor and batch. It cannot select a different shared revision.
export function useWorkspace(id, onLogout) {
  const root = '/projects/'+id
  const [state, setState] = useState(null)
  const [cursor, setCursor] = useState(null)
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const writes = useRef(Promise.resolve())
  const generation = useRef(0)
  const request = useRef(0)
  const current = useRef(null)
  const conflicted = useRef(false)

  const report = useCallback(error => {
    if (error.status===401) onLogout()
    else setProblem(error.message)
  },[onLogout])

  const navigate = useCallback(change => {
    if (!current.current || conflicted.current) return
    const next = {...current.current,...change}
    current.current = next
    setCursor(next)
    // Serialize fast row changes, including a page change immediately after a click.
    writes.current = writes.current.then(async()=>{
      if (conflicted.current) return
      const {batch, ...body} = next
      const result = await api(root+'/batches/'+batch+'/workspace/cursor',{
        method:'PUT', body:{...body, generation:generation.current}
      })
      generation.current = result.generation
    }).catch(error=>{
      conflicted.current = true
      report(error)
    })
  },[root,report])

  const refresh = useCallback(async (step=null) => {
    const serial = ++request.current
    try {
      await writes.current
      const data = await api(root+'/workspace')
      if (serial!==request.current) return
      const head = data.project.head_id
      const version = head ? await api(root+'/revisions/'+head) : null
      if (serial!==request.current) return
      if (data.project.id!==id || (head && (version.revision.id!==head ||
          version.revision.project_id!==id || version.revision.batch_id!==data.batch.id))) {
        throw new Error('版本与当前项目不一致，请刷新。')
      }
      const next = data.cursor && {...data.cursor, batch:data.batch.id, expected_head:head}
      // Pick a landing step only at load. A first visit can still navigate before
      // the server has acknowledged the user's first saved position.
      if (next?.generation===0 && version?.revision.stage>1) next.step='scope'
      generation.current = next?.generation || 0
      current.current = next
      conflicted.current = false
      setCursor(next)
      setState({...data,version})
      setProblem('')
      if (step) navigate({step})
    } catch(error) {
      if (serial===request.current) report(error)
    }
  },[root,id,navigate,report])

  useEffect(()=>{
    refresh()
    return () => { request.current++ }
  },[refresh])

  // Poll just the jobs, not the whole project. Do not replace an open drawing
  // or rewind the current position when a background candidate arrives.
  const designId = pending(state?.design) ? state.design.id : null
  const coverageId = pending(state?.version?.job) ? state.version.job.id : null
  useEffect(()=>{
    if (!designId && !coverageId) return
    let timer
    const controller = new AbortController()
    async function tick() {
      const {signal} = controller
      try {
        for (const jobId of [designId,coverageId].filter(Boolean)) {
          const job = await api(root+'/jobs/'+jobId,{signal})
          if (signal.aborted) return
          if (jobId===designId) {
            setState(prev=>prev?.design?.id===job.id ? {...prev,design:job} : prev)
          } else if (!pending(job)) {
            const version = await api(root+'/revisions/'+job.target,{signal})
            if (!signal.aborted) setState(prev=>prev?.version?.job.id===job.id ? {...prev,version} : prev)
          }
        }
        if (!signal.aborted) timer=setTimeout(tick,850)
      } catch(error) {
        if (!signal.aborted) report(error)
      }
    }
    timer=setTimeout(tick,350)
    return ()=>{controller.abort(); clearTimeout(timer)}
  },[root,designId,coverageId,report])

  async function run(task) {
    if (busy || conflicted.current) return
    setBusy(true)
    setProblem('')
    try {
      await writes.current
      if (!conflicted.current) await task()
    } catch(error) {report(error)}
    finally {setBusy(false)}
  }

  const base = root+'/batches/'+state?.batch?.id
  function compute() {
    return run(async()=>{
      const job=state.design
      const path=job?.status==='failed' ? root+'/jobs/'+job.id+'/retry' : base+'/design-runs'
      const result=await api(path,{method:'POST'})
      const design=await api(root+'/jobs/'+(result.job_id||job.id))
      setState(prev=>({...prev,design}))
    })
  }
  function adopt() {
    return run(async()=>{
      await api(base+'/design-runs/adopt',{method:'POST',body:{job_id:state.design.id,confirmed:true}})
      await refresh('check')
    })
  }
  return {root,state,cursor,problem,busy,navigate,refresh,adopt,compute}
}

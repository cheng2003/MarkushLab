import { useEffect, useRef } from 'react'
import { api } from './api'

const phases = {
  local:'本机正在核对结构和候选…',
  queued:'正在排队等待 AI 通道…',
  starting:'正在启动 WorkBuddy…',
  waiting:'正在等待 WorkBuddy 响应…',
  waiting_external:'正在等待模型响应…',
  analyzing:'WorkBuddy 正在分析…',
  verifying:'本机正在复验结果…',
}

// These are hints to prepare an empty environment. Never include project data.
const lastHint = new Map()
export function prepareAI(profile) {
  if (document.documentElement.dataset.localOnly==='true') return
  const now = performance.now()
  if (lastHint.has(profile) && now-lastHint.get(profile)<5000) return
  lastHint.set(profile,now)
  api('/ai/prepare/'+profile,{method:'POST'}).catch(()=>{})
}

export function prepareOnIntent(profile,enabled=true) {
  if (!enabled) return {}
  const hint = ()=>prepareAI(profile)
  return {onMouseEnter:hint,onFocus:hint}
}

// Only for transient previews. No saved changes or durable jobs use this path.
/**
 * @param {string} path
 * @param {FormData | Record<string, unknown>} body
 * @param {AbortSignal} signal
 * @param {(message: string) => void} onStage
 */
export async function previewRequest(path, body, signal, onStage, previewGrant = '') {
  const profile = body instanceof FormData ? 'image' : body.use_model ? 'chain'
    : body.ai_assign || body.ai_classify ? 'standard' : null
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('')
  const statusPath = '/ai/previews/'+id
  const polling = new AbortController()
  const began = performance.now()
  const cancel = ()=>{
    polling.abort()
    // This POST must outlive the aborted preview and its React component.
    api(statusPath+'/cancel',{method:'POST',keepalive:true}).catch(()=>{})
  }
  let previous = ''
  async function poll() {
    if (!document.hidden) {
      let message = ''
      let unsupported = false
      try {
        const {stage} = await api(statusPath,{signal:polling.signal,cache:'no-store'})
        message = phases[stage] || ''
      } catch (error) {
        unsupported = [401,403,404,405].includes(error.status)
      }
      if (polling.signal.aborted) return
      if (previous!==message) {
        previous=message
        onStage(message)
      }
      if (unsupported) return
    }
    timer=window.setTimeout(poll,performance.now()-began>15000?1800:800)
  }
  signal.throwIfAborted()
  signal.addEventListener('abort',cancel,{once:true})
  let timer=window.setTimeout(poll,450)
  try {
    return await api(path, { method: 'POST', body, signal, previewId: id, previewGrant })
  } finally {
    // Each prepared runner is single-use. A later user action can prepare another.
    if (profile) lastHint.delete(profile)
    signal.removeEventListener('abort',cancel)
    window.clearTimeout(timer)
    polling.abort()
  }
}

// A stopped request must never unlock a newer one or apply late results.
export function usePreviewRequest(onBusy,onError) {
  const active = useRef(null)
  useEffect(()=>()=>{
    active.current?.abort()
    active.current=null
  },[])
  return async (message,path,body,accept)=>{
    if (active.current) return
    const controller = new AbortController()
    active.current=controller
    const stop=()=>{
      if (active.current!==controller) return
      active.current=null
      controller.abort()
      onBusy('')
    }
    onError('')
    onBusy({message,stop})
    try {
      const response=await previewRequest(path,body,controller.signal,phase=>onBusy({message:phase||message,stop}))
      if (!controller.signal.aborted) await accept(response,controller.signal)
    } catch (error) {
      if (!controller.signal.aborted) onError(error.message)
    } finally {
      if (active.current===controller) {
        active.current=null
        onBusy('')
      }
    }
  }
}

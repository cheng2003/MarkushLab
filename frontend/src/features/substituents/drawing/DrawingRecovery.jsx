import React,{useEffect,useState} from 'react'
import {api} from '../../../services/api'
import {drawingResumeKey,draftUrl} from './drawingSession'

// Sources remain separate: the canvas, explicit scratch choices and the last
// calculation do not have the same lifetime or carry the same user decisions.
export default function DrawingRecovery({workspace,drawing,locked,mode}) {
  const {root,actor,state:{batch,version}}=workspace
  const base=root+'/batches/'+batch.id
  const head=version?.revision.id||null
  const [data,setData]=useState(null)
  useEffect(()=>{
    const ctl=new AbortController()
    const options={signal:ctl.signal}
    let job
    try {job=sessionStorage.getItem(drawingResumeKey(root,batch.id,head,actor,mode))} catch { /* unavailable */ }
    const url=draftUrl(base+'/drawing',mode,/^[a-f0-9]{32}$/.test(job)?job:null,!!head)
    Promise.allSettled([api(url,options),api(base+'/workspace/canvases?mode='+mode,options)])
      .then(([saved,canvases])=>{
        if(ctl.signal.aborted)return
        const scratch=saved.value?.draft?.expected_head===head?saved.value:null
        const candidate=saved.value?.candidate
        setData({scratch,previous:saved.value?.previous,job:candidate?.id===job?candidate:null,canvas:canvases.value?.[0],failed:!!(saved.reason||canvases.reason)})
      })
    return ()=>ctl.abort()
  },[root,actor,base,batch.id,head,mode])
  if(!data)return null
  const {scratch,previous,job,canvas,failed}=data
  let caption=''
  try{
    const counts=JSON.parse(sessionStorage.getItem('drawing-counts:'+draftUrl(base+'/drawing',mode)))
    if(scratch&&counts?.token===scratch.token&&Number.isInteger(counts.waiting))
      caption=' · 已选 '+counts.count+' 条，待选 '+counts.waiting+' 条'
  }catch{/* Counts are a local convenience only. */}
  const label=head?'当前基础稿':'尚未建稿'
  const date=value=>new Date(value*1000).toLocaleString('zh-CN')
  return <>
    {failed&&<small className="v2-warn">部分进度读取失败，请从项目管理重新读取项目。</small>}
    {scratch&&<button className="button secondary small" disabled={locked} title={date(scratch.created)+' · 恢复本批暂存的偏好和手选，需重新核对'}
      onClick={()=>drawing.current.openProgress({token:scratch.token})}>继续核对暂存的拆分{caption}</button>}
    {(job||canvas||previous)&&<details className="ws-continue">
      <summary>继续上次操作</summary>
      <small>{label} · 恢复后需重新核对，不会改动项目稿。</small>
      {job&&<div>
        <button className="text-button" disabled={locked}
          onClick={()=>drawing.current.openProgress({job:job.id})}>{job.status==='done'?'恢复上次通式和候选':'继续等待上次匹配'}</button>
        <small>{date(job.created)} · 仅此标签页，未暂存的手选不恢复</small>
      </div>}
      {previous&&<div>
        <button className="text-button" disabled={locked}
          onClick={()=>drawing.current.openFormula(previous.group,true,previous.pins)}>用上次暂存的通式重新匹配</button>
        <small>{date(previous.created)} · 基础稿已变更，旧稿的拆分选择不会套用</small>
      </div>}
      {canvas&&<div>
        <button className="text-button" disabled={locked}
          onClick={()=>drawing.current.openCanvas(null,canvas.group,canvas.pins)}>继续编辑最近的画布</button>
        <small>{date(canvas.updated)} · {canvas.stale?'基于旧稿，请重新匹配':'尚未提交'}
          {canvas.pins?.length?' · 保留 '+canvas.pins.length+' 处选区锁':''}，更多画布见「个人备选」</small>
      </div>}
    </details>}
  </>
}

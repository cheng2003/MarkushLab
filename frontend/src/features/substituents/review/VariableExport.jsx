import FragmentEvidence from './FragmentEvidence'
import { downloadWordFile } from '../../../services/wordDownload'
import React,{useEffect,useRef,useState} from 'react'
import {Busy,Modal} from '../../../components/WorkbenchUi'

export default function VariableExport({choices,data,references,initial,current,path,onClose,skipped=0,actual=false}) {
  const {variables,rows,digest}=data
  const scope=JSON.stringify([path,digest,initial,actual])
  const prior=choices.get(scope)
  const [keys,setKeys]=useState(prior?.keys??(initial?[initial]:variables.map(v=>v.key)))
  const [editable,setEditable]=useState(prior?.editable??true)
  const active=useRef(null)
  useEffect(()=>()=>active.current?.abort(),[])
  function close(){
    if(active.current){
      choices.set(scope,{keys,editable})
      active.current.abort()
    }else if(error)choices.set(scope,{keys,editable})
    else choices.delete(scope)
    onClose()
  }
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const selected=variables.filter(v=>keys.includes(v.key))
  const name=c=>[references.get(c.group),c.label].filter(Boolean).join(' · ')
  const affected=rows.filter(r=>!['verified','skipped'].includes(r.status))
  const count=selected.reduce((n,col)=>n+col.values.length,0)
  const choose=next=>{setKeys(next);setError('');setNotice('')}
  async function download() {
    if(active.current)return
    const controller=new AbortController()
    active.current=controller
    setError('');setNotice('');setBusy(true)
    try {
      const format=await downloadWordFile('/api'+path+'/word',{
        signal:controller.signal,body:{digest,variables:keys,editable,actual},
        filename:mode=>(actual?'具体取代基-':'取代基来源表-')+(selected.length===1?
          ((references.get(selected[0].group)||'式（I-1）')+'-'+selected[0].label).replace(/[\\/:*?"<>|]/g,'_'):selected.length+'个变量')+'-'+(mode==='chemdraw'?'ChemDraw':'图文')+'.docx',
        failure:'文件生成失败，请刷新后再试。',missingFormat:'无法确认导出格式。',
      })
      if(controller.signal.aborted)return
      setNotice(format==='chemdraw'?'已生成含 ChemDraw 对象的 Word，请在桌面端核对可编辑性。':'已生成图文版 Word，结构图为图片。')
    } catch(e) {if(!controller.signal.aborted)setError(e.message)}
    finally {
      active.current=null
      if(!controller.signal.aborted)setBusy(false)
    }
  }
  return <Modal title={actual?'导出具体取代基':'导出取代基来源表'} pending={busy} onClose={close}>
    <div className="ws-export">
      {variables.length>1&&<div className="v2-row"><button className="text-button" disabled={busy}
        onClick={()=>choose(keys.length===variables.length?[]:variables.map(v=>v.key))}>
        {keys.length===variables.length?'清空选择':'选择全部变量'}</button>
        {current&&<button className="text-button" disabled={busy} onClick={()=>choose([current.key])}>
          仅选 {name(current)}</button>}</div>}
      {variables.map(c=><label key={c.key}><input type="checkbox" checked={keys.includes(c.key)} disabled={busy}
        onChange={e=>choose(e.target.checked?[...keys,c.key]:keys.filter(k=>k!==c.key))}/>
        <strong>{name(c)}</strong>{references.size>1&&' · '+c.group} · {c.values.length} 种</label>)}
      <div className="ws-impact">
        <strong>待导出 {selected.length} 个变量 · {count} 种取值</strong>
        {selected.map(c=>{
          const pending=new Set(c.values.flatMap(v=>v.pending)).size
          return pending>0&&<span key={c.key} className="v2-warn">{name(c)} · {pending} 条待核对</span>
        })}
        {skipped>0&&<small>本批已跳过 {skipped} 条构型提醒，Word 将单列这些编号。</small>}
        {affected.length>0&&<p className="v2-warn">整批仍有 {affected.length} 条待核对。未分配的行不计入取值。</p>}
        {selected.some(c=>c.values.some(v=>v.sites.length>1))&&<p>多端联合片段会保留完整结构及连接端。</p>}
        <small>{actual?'按变量去重排列全部取值，不受列表筛选影响。':'按本批全部取值导出，含次数及来源编号，不受列表筛选影响。'}</small>
      </div>
      <small>需要整篇专利稿，请到「正文与导出」。</small>
      <FragmentEvidence data={data} keys={keys}/>
      <label><input type="checkbox" checked={editable} disabled={busy} onChange={e=>{setEditable(e.target.checked);choose(keys)}}/>
        使用 ChemDraw 对象（需本机支持）</label>
      {error&&<p role="alert" className="field-error">{error}</p>}
      {notice&&<p role="status">{notice}</p>}
      <div className="modal-footer">
        <button className="button secondary" onClick={close}>返回核对</button>
        {busy&&<small>返回或按 Esc 可停止等待，不接收后续文件。服务器可能仍在生成。</small>}
        <button className="button primary" disabled={!keys.length||busy} onClick={download}>
          {busy?<Busy>正在生成…</Busy>:(actual?'下载具体取代基 Word（':'下载来源表 Word（')+selected.length+' 个变量）'}</button>
      </div>
    </div>
  </Modal>
}

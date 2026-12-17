import React,{useState} from 'react'
import {Busy,Modal} from '../common'

export default function VariableExport({data,initial,path,onClose}) {
  const {variables,rows,digest}=data
  const [keys,setKeys]=useState(initial?[initial]:variables.map(v=>v.key))
  const [editable,setEditable]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const selected=variables.filter(v=>keys.includes(v.key))
  const affected=rows.filter(r=>r.status!=='verified')
  const count=selected.reduce((n,col)=>n+col.values.length,0)
  const choose=next=>{setKeys(next);setError('');setNotice('')}
  async function download() {
    setError('');setNotice('');setBusy(true)
    try {
      const response=await fetch('/api'+path+'/word',{method:'POST',
        headers:{'Content-Type':'application/json','X-Markush-Request':'1'},
        body:JSON.stringify({digest,variables:keys,editable})})
      if (!response.ok) {
        const detail=(await response.json().catch(()=>({}))).detail
        throw new Error(typeof detail==='string'?detail:'文件生成失败，请刷新后再试。')
      }
      const format=response.headers.get('X-Markush-Word-Format')
      if(!['images','chemdraw'].includes(format)) throw new Error('无法确认导出格式。')
      const url=URL.createObjectURL(await response.blob())
      const anchor=document.createElement('a')
      anchor.href=url
      anchor.download='取代基核对表-'+selected.length+'个变量-'+(format==='chemdraw'?'ChemDraw':'图文')+'.docx'
      anchor.click()
      setTimeout(()=>URL.revokeObjectURL(url),30000)
      setNotice(format==='chemdraw'?'已生成含 ChemDraw 对象的 Word，请在桌面端核对可编辑性。':'已生成图文版 Word，结构图为图片。')
    } catch(e) {setError(e.message)}
    finally {setBusy(false)}
  }
  return <Modal title="导出取代基核对表" pending={busy} onClose={()=>{if(!busy)onClose()}}>
    <div className="ws-export">
      <div className="v2-row"><strong>选择实际取值</strong><button className="text-button" disabled={busy}
        onClick={()=>choose(keys.length===variables.length?[]:variables.map(v=>v.key))}>
        {keys.length===variables.length?'清空选择':'选择全部变量'}</button></div>
      {variables.map(c=><label key={c.key}><input type="checkbox" checked={keys.includes(c.key)} disabled={busy}
        onChange={e=>choose(e.target.checked?[...keys,c.key]:keys.filter(k=>k!==c.key))}/>
        <strong>{c.label}</strong> · {c.group} · {c.values.length} 种</label>)}
      <div className="ws-impact">
        <strong>待导出 {selected.length} 个变量 · {count} 种取值</strong>
        {selected.map(c=><span key={c.key}>{c.group} / {c.label} · {c.values.length} 种 · {new Set(c.values.flatMap(v=>v.pending)).size} 条待核对</span>)}
        {affected.length>0&&<p className="v2-warn">整批仍有 {affected.length} 条待核对。未分配的行不计入取值。</p>}
        {selected.some(c=>c.values.some(v=>v.sites.length>1))&&<p>多端联合片段会保留完整结构及连接端。</p>}
        <small>文件只含已选变量的完整取值、次数和来源编号。分层定义与建议拓展不计入。</small>
      </div>
      <label><input type="checkbox" checked={editable} disabled={busy} onChange={e=>{setEditable(e.target.checked);choose(keys)}}/>
        使用 ChemDraw 对象（需本机支持）</label>
      {error&&<p role="alert" className="field-error">{error}</p>}
      {notice&&<p role="status">{notice}</p>}
      <div className="modal-footer">
        <button className="button secondary" disabled={busy} onClick={onClose}>返回核对</button>
        <button className="button primary" disabled={!keys.length||busy} onClick={download}>
          {busy?<Busy>正在生成…</Busy>:'下载所选变量 Word'}</button>
      </div>
    </div>
  </Modal>
}

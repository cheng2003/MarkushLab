import React,{useEffect,useState} from 'react'
import {api} from '../api'
import {simpleFragmentName} from '../FormulaSubstituents'
import {Busy,Modal,Mol} from '../common'
import {applyConfirmedChange,SaveImpact,usePreviewTicket} from '../Stage1Save'
import ChemicalAdvice,{Description} from './ChemicalAdvice'

export default function AssignmentDialog({workspace,row,group,onClose}) {
  const {root,state:{version,batch},refresh}=workspace
  const revision=version.revision.id
  const path=root+'/revisions/'+revision+'/workspace/assignments'
  const line=row.line
  const [packet,setPacket]=useState(null)
  const [picked,setPicked]=useState(null)
  const [focus,setFocus]=useState(line)
  const [lines,setLines]=useState([line])
  const [highlight,setHighlight]=useState(null)
  const [lock,setLock]=useState(false)
  const [plan,setPlan]=useState(null)
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')
  usePreviewTicket(plan?.preview_id)
  useEffect(()=>{
    const controller=new AbortController()
    api(path,{method:'POST',body:{line,group},signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setPacket(data)})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,line,group])
  const members=packet?.choices[0].rows||[]
  const record=batch.records.find(r=>r.line===focus)
  function reset(){setPlan(null);setError('')}
  function pick(i,scope){
    reset();setPicked(i);setHighlight(null)
    if(scope)setLines(scope==='family'?members.map(r=>r.line):[line])
  }
  async function submit(){
    setBusy(plan?'正在保存新版本…':'正在逐条回拼并核对整稿…')
    setError('')
    try{
      if(plan){
        await applyConfirmedChange(root,revision,plan.preview_id)
        onClose()
        await refresh('check')
      }else setPlan(await api(path+'/preview',{method:'POST',body:{line,group,action:packet.choices[picked].id,lines,lock}}))
    }catch(e){setError(e.message)}
    finally{setBusy('')}
  }
  return <Modal wide title={'比较取代基归属 · '+row.id} pending={!!busy} onClose={()=>{if(!busy)onClose()}}>
    <div className="ws-cut">
      {packet?<div className="ws-cut-grid">
        <section>
          <h3>逐项比较 · {record.id}</h3>
          <p>{packet.reason} 每种方案均能还原原分子，位置需要人工确认。</p>
          <div className="ws-pair"><div><strong>原始结构</strong>
            <Mol smiles={record.raw||record.key} atoms={highlight?.atom_indices} alt="候选对应原图"/></div>
            <div><strong>{group}</strong><Mol smiles={packet.core}
              xSites={version.revision.data.groups.find(g=>g.name===group)?.x_sites||0}/></div></div>
          {highlight&&<small>{highlight.alignment==='unique'?'已高亮原图对应原子':'位置映射不唯一或无独立原子，未推测高亮。'}</small>}
          {packet.choices.map((option,i)=><div className="ws-option" key={option.id} data-selected={picked===i}>
            <label><input type="radio" name="ws-assignment" disabled={!!busy} checked={picked===i} onChange={()=>pick(i)}/>
              方案 {i+1}</label>
            <div className="ws-segments">{option.rows.find(r=>r.line===focus).terms.map((t,n)=>
              <button className="ws-part" aria-pressed={highlight===t} key={n} onClick={()=>setHighlight(t)}>
                <strong>{t.sites.join(' / ')}</strong>
                {t.kind==='fragment'?<Mol compact smiles={t.value} substituent/>:<span>{t.text||t.value}</span>}
                {t.kind==='fragment'&&<span>{simpleFragmentName(t.value)}</span>}<Description stats={t.features}/><small>同位取值已有 {t.known} 条</small>
              </button>)}</div></div>)}
        </section>
        <section>
          <h3>应用范围</h3>
          <p>仅列出具有对应切法且尚未确认的原始编号。点击编号查看各自的归属。</p>
          <div className="ws-buttons">{members.map(r=><label key={r.line}>
            <input type="checkbox" checked={lines.includes(r.line)} disabled={r.line===line||!!busy}
              aria-label={'同时处理 '+r.id} onChange={e=>{
                reset();setLines(e.target.checked?[...lines,r.line]:lines.filter(n=>n!==r.line))
              }}/>
            <button className="ws-pill" aria-pressed={focus===r.line}
              onClick={()=>{setFocus(r.line);setHighlight(null)}}>{r.id}</button></label>)}</div>
          <label><input type="checkbox" checked={lock} disabled={!!busy}
            onChange={e=>{reset();setLock(e.target.checked)}}/>锁定本次确认的归属</label>
          <ChemicalAdvice enabled={packet.agent} path={path} target={{line,group}} busy={busy} setBusy={setBusy}
            options={packet.choices.map((c,i)=>({id:c.id,label:'方案 '+(i+1)}))} choose={pick}/>
          {plan&&<div className="ws-impact"><strong>方案 {picked+1} · 本次确认 {plan.strict.applied_ids.join('、')}</strong>
            <p>保留其余编号的当前状态。{lock?'保存后将锁定这些编号。':''}</p>
            <SaveImpact item={plan.strict}/></div>}
        </section>
      </div>:!error&&<Busy>正在重新核对可用切法…</Busy>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">{busy&&<Busy>{busy}</Busy>}
        <button className="button secondary" disabled={!!busy} onClick={onClose}>取消</button>
        <button className="button primary" disabled={!!busy||picked===null} onClick={submit}>
          {plan?'确认归属并保存新版本':'预览归属影响'}</button>
      </div>
    </div>
  </Modal>
}

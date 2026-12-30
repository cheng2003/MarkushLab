import React,{useEffect,useState} from 'react'
import {ArrowRight} from 'lucide-react'
import {api} from '../../services/api'
import { Busy, Field, Modal } from '../../components/WorkbenchUi'
import { ValueFigure } from '../substituents/ValueFigure'

function LayerValues({column}){
  const [query,setQuery]=useState('')
  const id=query.trim()
  const visible=id?column.values.filter(v=>v.ids.includes(id)):column.values
  return <details className="st-variable">
    <summary>{column.group} · {column.label} · {column.values.length} 种</summary>
    {(column.values.length>8||column.values.some(v=>v.ids.length>8))&&<div className="input-find">
      <input type="search" aria-label={'查找 '+column.label+' 来源编号'} placeholder="精确查来源编号"
        value={query} onChange={e=>setQuery(e.target.value)}/>
      {id&&<span>显示 {visible.length} 种</span>}
    </div>}
    <div className="st-fragments">{visible.map(v=><div key={v.id}>
            {v.text && !v.ring ? v.text : <ValueFigure item={v} alt={column.label + ' 取值'} />}
      {v.ids.length>8?<details><summary>来源 {v.ids.length} 条</summary>
        <small>{v.ids.join('、')}</small></details>:<small>来源 {v.ids.join('、')}</small>}
    </div>)}</div>
  </details>
}

export function ActualValues({root,revision,expanded}){
  const [open,setOpen]=useState(expanded)
  const [reply,setReply]=useState(null)
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    if(!open||reply)return
    const controller=new AbortController()
    setError('')
    api(root+'/revisions/'+revision.id+'/workspace/variables',{signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted)setReply(value)})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[root,revision.id,open,reply,retry])
  return <details className="st-values" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>基础稿实际取值</summary>
    {open&&(error?<p role="alert">{error} <button className="text-button" onClick={()=>setRetry(n=>n+1)}>重试</button></p>:
      !reply?<Busy>正在读取基础稿取值…</Busy>:<>
        {!reply.variables.length&&<p>该稿只有固定结构，暂无变量取值。</p>}
        {reply.variables.map(c=><LayerValues column={c} key={c.key}/>)}
      </>)}
  </details>
}

export default function LayerSetup({data,version,go,preferences,setPreferences,failed,refs,canWrite,editRules,available,hasCase,busy,modelEnabled,refresh,onGenerate}){
  const {kind,question,model}=preferences
  const change=patch=>setPreferences(prev=>({...prev,...patch}))
  const [confirm,setConfirm]=useState(false)
  const upper=kind==='upper'
  const models=data.layering_models||[]
  const cases=refs.filter(r=>r.kind==='case').length
  const manual=cases||version.revision.data.case_evidence_ids.length
  const provider=data.layering_provider==='deepseek'?'DeepSeek':'WorkBuddy'
  const invalid=!upper&&refs.length>0&&(!cases||refs.length>12)
  const enabled=available&&hasCase&&!busy&&!invalid
  const request=()=>onGenerate({kind,model:model||undefined,question:question.trim(),ids:refs.map(r=>r.id)})
  return <aside className="panel st-setup">
    <h3>撰写要求</h3>
    <div className="form-strip"><strong>案例 {cases} 条 · 本案依据 {refs.length-cases} 条</strong>
      <button className="text-button" onClick={()=>go('reference')}>选择条款</button></div>
    <button className={'button small '+(available?'secondary':'primary')} disabled={!canWrite||busy} onClick={editRules}>手动撰写分层稿</button>
    {!manual&&<small>手动撰写需先勾选参考条款。修改独立项范围时请一并选择本案依据。</small>}
    <div className="st-divider"/>
    {available&&<>
    <Field label="AI 撰写内容"><select value={kind} disabled={busy} onChange={e=>change({kind:e.target.value})}>
      <option value="upper">上位实施方案</option>
      {data.layering_auto&&<option value="claims">权利要求分层建议</option>}
    </select></Field>
    {upper?<p>根据基础稿取值自动检索参考页，提出上位类别。可单独导出实施方案，正式分层稿需另行撰写或采纳。</p>:
      <><p>{refs.length?'使用本次勾选的条款。':'未勾选条款时，自动检索案例与本案依据。'}采纳建议后会另存新稿。</p>
        <Field label="分层撰写要求（选填）"><textarea rows={4} maxLength={1600} value={question} disabled={busy}
          placeholder="说明希望保留的范围和从属项的限定顺序" onChange={e=>change({question:e.target.value})}/></Field></>}
    {models.length>0&&<details><summary>模型设置{model&&' · '+(models.find(m=>m.id===model)?.name||'已选择')}</summary><Field label="分层模型"><select value={model} disabled={busy} onChange={e=>change({model:e.target.value})}>
      <option value="">沿用当前配置</option>
      {models.map(m=><option value={m.id} key={m.id}>{m.name}</option>)}
    </select></Field></details>}
    <button className="button primary small" disabled={!enabled} onClick={()=>setConfirm(true)}>
      {busy?'分层任务处理中…':(failed?'重试生成':'生成')+(upper?'上位实施方案':'权利要求分层建议')} <ArrowRight size={15}/></button>
    </>}
    {!available?modelEnabled&&<small role="status">当前未提供可用的分层模型，可继续手动撰写。
      <button type="button" className="text-button" onClick={()=>refresh()}>重新读取配置</button></small>:
      !hasCase?<small>请先上传参考专利，等待解析完成。</small>:
      invalid?<small role="alert">请勾选至少一条案例，连同本案依据最多选择 12 条。</small>:null}
    {confirm&&<Modal title="确认分层分析范围" onClose={()=>setConfirm(false)}>
      <div className="dialog-form"><p>将通过 {provider} 处理基础稿中的结构、变量和参考资料。仅使用已获授权的数据。</p>
        <p>{upper?'上位实施方案会自动选取参考页，可能包含原件图像。手选条款不限制自动检索范围。':
          (refs.length?'本次发送已选的 '+refs.length+' 条依据':'本次自动选取参考案例和本案依据')+'、权利要求及撰写要求。'}</p>
        <p>生成结果供核对，不会直接改写已确认的基础稿。</p>
        <div className="modal-footer"><button className="button secondary" onClick={()=>setConfirm(false)}>取消</button>
          <button className="button primary" disabled={!enabled} onClick={()=>{setConfirm(false);request()}}>确认授权并生成</button></div>
      </div>
    </Modal>}
  </aside>
}

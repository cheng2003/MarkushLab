import React,{useState} from 'react'
import {api} from '../api'
import {Busy,Modal,Mol} from '../common'
import {planBlocked,SaveImpact} from '../Stage1Save'
import {useReviewChange} from './useReviewChange'

function Impact({item}){
  const open=planBlocked(item)||!!item.manuscript?.affected.length||!!item.anchor_moved_ids?.length||
    !!item.anchor_unverified_ids?.length||!!item.ambiguous_ids?.length
  return <>
    <b>整稿还原 {item.before} → {item.after} / {item.total}</b>
    <details open={open} className="ws-organize-details">
      <summary>查看取值、正文和覆盖范围变化</summary>
      <div className="ws-impact"><SaveImpact item={item}/></div>
    </details>
  </>
}

export default function Organize({workspace,group}){
  const {revision}=workspace.state.version
  const groups=revision.data.groups
  const [open,setOpen]=useState(false)
  const [selected,setSelected]=useState(null)
  const [plan,setPlan]=useState(null)
  const close=()=>{setOpen(false);setPlan(null);setSelected(null)}
  const {preview,save,busy,error,setError,cancel}=useReviewChange(workspace,close,plan?.preview_id)
  const path=workspace.root+'/revisions/'+revision.id+'/workspace/variables/organize'
  const picked=groups.find(g=>g.name===selected)
  function start(only){
    if(!picked)return
    preview('正在用保留的通式重新匹配…',()=>api(path,{method:'POST',body:{only,group:selected}}),setPlan)
  }
  return <>
    <button className="button secondary small" title="看图选择要保留或移出的通式"
      onClick={()=>{setError('');setSelected(group?.name||null);setOpen(true)}}>整理通式</button>
    {open&&<Modal title="整理通式" onClose={cancel} pending={!!busy} wide>
      <div className="ws-export ws-organize">
        {busy&&<Busy>{busy}</Busy>}
        {error&&<p role="alert" className="field-error">{error}</p>}
        {!plan?<><p>选择一张图，再预览要保留或移出的通式。原始输入和历史稿都会保留。</p>
          <div className="ws-formulas" role="group" aria-label="选择通式">
            {groups.map(g=>{
              const count=Object.keys(g.assignments).length
              return <button key={g.name} type="button" aria-pressed={selected===g.name} disabled={!!busy}
                aria-label={'选择通式 '+g.name} onClick={()=>{setSelected(g.name);setError('')}}>
                <span><b>{g.name}</b><small>{selected===g.name?'✓ 已选':''}</small></span>
                <Mol smiles={g.core} xSites={g.x_sites||Number(!!g.x1)} alt={g.name+' 结构'}/>
                <small>{count?'已分配 '+count+' 条':'尚无分配'}{group?.name===g.name?' · 画布当前通式':''}</small>
              </button>
            })}
          </div>
          <div className="modal-footer">
            <span>{picked?'已选 '+picked.name:'请先选图'}</span>
            <button className="button secondary" disabled={!!busy} onClick={cancel}>取消</button>
            <button className="button secondary" disabled={!picked||!!busy} onClick={()=>start(false)}>移出当前方案</button>
            <button className="button primary" disabled={!picked||!!busy} onClick={()=>start(true)}>仅保留此式</button>
          </div>
        </>:<>
          <div className="ws-organize-summary">
            <Mol compact smiles={picked.core} xSites={picked.x_sites||Number(!!picked.x1)} alt={'所选通式 '+picked.name}/>
            <div><strong>{plan.removed.includes(picked.name)?'移出所选图':'保留所选图'} · {picked.name}</strong>
              {plan.removed.includes(picked.name)
                ?<p>将保留 {groups.filter(g=>!plan.removed.includes(g.name)).map(g=>g.name).join('、')}</p>
                :<p>将移出 {plan.removed.join('、')}</p>}</div>
          </div>
          <p>原始输入和历史稿保留。仅自动转移可唯一确认的归属。</p>
          {!!Object.keys(plan.transferred).length&&<details><summary>重新分配 {Object.keys(plan.transferred).length} 条</summary>
            {Object.entries(plan.transferred).map(([id,name])=><p key={id}>{id} → {name}</p>)}</details>}
          {plan.unassigned.length>0&&<p className="v2-warn">回到待分配 {plan.unassigned.length} 条 · {plan.unassigned.join('、')}</p>}
          <Impact item={plan.strict}/>
          <div className="modal-footer">
            <button className="button secondary" disabled={!!busy} onClick={()=>{setError('');setPlan(null)}}>重新选图</button>
            <button className="button secondary" disabled={!!busy} onClick={cancel}>取消</button>
            <button className="button primary" disabled={!!busy||planBlocked(plan.strict)}
              onClick={()=>save(plan.preview_id,'正在保存…',()=>setPlan(null))}>确认整理并保存新版本</button>
          </div>
        </>}
      </div>
    </Modal>}
  </>
}

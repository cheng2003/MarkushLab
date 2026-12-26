import React,{useState} from 'react'
import {api} from '../../../services/api'
import {Busy,Modal,Mol} from '../../../components/WorkbenchUi'
import {planBlocked,SaveImpact} from '../../revisions/RevisionSave'
import {useReviewChange} from './useReviewChange'
import {Changes} from './ReviewOptions'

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

export default function Organize({workspace,group,removed}){
  const {revision}=workspace.state.version
  const groups=revision.data.groups
  const [open,setOpen]=useState(false)
  const [selected,setSelected]=useState(null)
  const [archive,setArchive]=useState([])
  const [restore,setRestore]=useState(null)
  const [name,setName]=useState('')
  const [plan,setPlan]=useState(null)
  const close=()=>{setOpen(false);setPlan(null);setSelected(null);setName('');setRestore(null)}
  const {preview,save,busy,error,setError,cancel}=useReviewChange(workspace,close,plan?.preview_id)
  const path=workspace.root+'/revisions/'+revision.id+'/workspace/variables'
  const picked=restore||groups.find(g=>g.name===selected)
  function show(){
    setError('');setSelected(group?.name||null);setOpen(true)
    if(removed)setArchive(removed)
    else preview('正在读取通式…',()=>api(path),data=>setArchive(data.removed_formulas||[]))
  }
  function start(operation,only){
    if(!picked)return
    const body=restore?{token:restore.token,name}:{group:selected,...(operation==='organize'?{only}:{name})}
    preview('正在核对原始行与现有归属…',()=>api(path+'/'+operation,{method:'POST',body}),
      result=>setPlan({...result,operation}))
  }
  return <>
    <button className="button secondary small" title="看图选择要保留或移出的通式"
      onClick={show}>整理通式</button>
    {open&&<Modal title="整理通式" onClose={cancel} pending={!!busy} wide>
      <div className="ws-export ws-organize">
        {busy&&<Busy>{busy}</Busy>}
        {error&&<p role="alert" className="field-error">{error}</p>}
        {!plan?<><p>选择通式后预览影响。移出已采用通式会保留原分子和历史稿。</p>
          <div className="ws-formulas" role="group" aria-label="选择通式">
            {groups.map(g=>{
              const count=Object.keys(g.assignments).length
              return <button key={g.name} type="button" aria-pressed={!restore&&selected===g.name} disabled={!!busy}
                aria-label={'选择通式 '+g.name} onClick={()=>{setRestore(null);setSelected(g.name);setName('');setError('')}}>
                <span><b>{g.name}</b><small>{selected===g.name?'✓ 已选':''}</small></span>
                <Mol smiles={g.core} xSites={g.x_sites||Number(!!g.x1)} alt={g.name+' 结构'}/>
                <small>已采用 · {count?'已分配 '+count+' 条':'尚无分配'}{group?.name===g.name?' · 画布当前通式':''}</small>
              </button>
            })}
          </div>
          {!!archive.length&&<details className="ws-removed" open={groups.length===1||!!restore}>
            <summary>已移出 {archive.length} 张 · 恢复单张通式</summary>
            <div className="ws-formulas">{archive.map(g=><button key={g.token} type="button" disabled={!!busy}
              aria-pressed={restore===g} aria-label={'选择已移出通式 '+g.name} onClick={()=>{
                setRestore(g);setName(g.name);setSelected(null);setError('')
              }}><span><b>{g.name}</b><small>已移出</small></span>
              <Mol smiles={g.core} xSites={g.x_sites} alt={g.name+' 原结构'}/>
              <small>原有 {g.count} 条 · {new Date(g.time*1000).toLocaleString()}</small></button>)}</div>
          </details>}
          {picked&&<div className="ws-buttons">
            <label>{restore?'恢复名称':'通式改名'} <input aria-label="通式新名称" value={name} maxLength={100} disabled={!!busy}
              placeholder={picked.name} onChange={e=>setName(e.target.value)}/></label>
            {!restore&&<button className="text-button" disabled={!!busy||!name.trim()||name.trim()===picked.name}
              onClick={()=>start('rename-formula')}>预览改名</button>}
          </div>}
          {groups.length===1&&!restore&&<small>当前稿需保留至少一张通式，可改名或恢复已移出的通式。</small>}
          <div className="modal-footer">
            <span>{picked?'已选 '+picked.name:'请先选图'}</span>
            <button className="button secondary" disabled={!!busy} onClick={cancel}>取消</button>
            {restore?<button className="button primary" disabled={!!busy||!name.trim()} onClick={()=>start('restore-formula')}>预览恢复单式</button>:
              groups.length>1&&<>
                <button className="button secondary" disabled={!picked||!!busy} onClick={()=>start('organize',false)}>移出当前方案</button>
                <button className="button primary" disabled={!picked||!!busy} onClick={()=>start('organize',true)}>仅保留此式</button>
              </>}
          </div>
        </>:<>
          <div className="ws-organize-summary">
            <Mol compact smiles={picked.core} xSites={picked.x_sites||Number(!!picked.x1)} alt={'所选通式 '+picked.name}/>
            {!plan.removed?<div><strong>{restore?'恢复通式':'通式改名'} · {picked.name}{name.trim()!==picked.name&&' → '+name}</strong></div>:
            <div><strong>{plan.removed.includes(picked.name)?'移出所选图':'保留所选图'} · {picked.name}</strong>
              {plan.removed.includes(picked.name)
                ?<p>将保留 {groups.filter(g=>!plan.removed.includes(g.name)).map(g=>g.name).join('、')}</p>
                :<p>将移出 {plan.removed.join('、')}</p>}</div>}
          </div>
          <Changes changes={plan.changes}/>
          {plan.removed&&<p>原始输入和历史稿保留。仅自动转移可唯一确认的归属。</p>}
          {!!Object.keys(plan.transferred||{}).length&&<details><summary>重新分配 {Object.keys(plan.transferred).length} 条</summary>
            {Object.entries(plan.transferred).map(([id,name])=><p key={id}>{id} → {name}</p>)}</details>}
          {plan.unassigned?.length>0&&<p className="v2-warn">回到待分配 {plan.unassigned.length} 条 · {plan.unassigned.join('、')}</p>}
          {Object.entries(plan.pending||{}).map(([id,issue])=>
            <p className="v2-warn" key={id}>编号 {id} 未自动转移 · {issue.reason}</p>)}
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

import React,{useEffect,useState} from 'react'
import {api} from '../api'
import {Busy, Modal, Mol} from '../common'
import {SaveImpact} from '../Stage1Save'
import {useReviewChange} from './useReviewChange'

import ChemicalAdvice,{Description} from './ChemicalAdvice'

const palette=['#0a957d','#cf721b','#6863c2','#3685b7','#ba4b75']
function Highlight({catalog,parts}){
  if(!parts?.length)return null
  return <svg viewBox="0 0 840 340" aria-hidden="true" className="ws-overlay">
    {parts.map((part,i)=><g key={i} stroke={palette[i%palette.length]} fill={palette[i%palette.length]}>
      {catalog.lines.map(([a,b],j)=>part.atoms.includes(a)&&part.atoms.includes(b)&&
        <line key={j} x1={catalog.points[a][0]} y1={catalog.points[a][1]} x2={catalog.points[b][0]} y2={catalog.points[b][1]}
          strokeWidth="24" strokeLinecap="round"/>)}
      {part.atoms.map(a=><circle key={a} cx={catalog.points[a][0]} cy={catalog.points[a][1]} r="13"/>)}
    </g>)}
  </svg>
}

export default function CutDialog({workspace,row,column,onClose}) {
  const {root,state:{version}}=workspace
  const revision=version.revision.id
  const path=root+'/revisions/'+revision+'/workspace/cuts'
  const [catalog,setCatalog]=useState(null)
  const [cut,setCut]=useState(null)
  const [goal,setGoal]=useState('none')
  const [multi,setMulti]=useState(false)
  const [extra,setExtra]=useState([])
  const [scope,setScope]=useState('one')
  const [plan,setPlan]=useState(null)
  const {busy,setBusy,error,setError,preview:loadPreview,save:commit,cancel}=useReviewChange(workspace,onClose,plan?.preview_id)
  const line=row.line,group=column.group,slot=column.slot
  useEffect(()=>{
    const controller=new AbortController()
    const {signal}=controller
    api(path,{method:'POST',body:{line,group,slot},signal}).then(data=>{
      if(!signal.aborted){setCatalog(data);setMulti(data.minimum>1)}
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,group,line,slot])
  function preview() {
    return loadPreview('正在逐条还原并检查影响…',()=>api(path+'/preview',{
      method:'POST',body:{line,group,slot,bond:cut.bond,additional:extra.map(c=>c.bond),scope,basis:catalog.basis},
    }),setPlan)
  }
  const save=()=>commit(plan.preview_id,'正在创建新版本…',()=>setPlan(null))
  const matches=catalog?.choices.filter(c=>c.goals.includes(goal))||[]
  const chosen=cut?[cut,...extra]:[]
  const select=item=>{
    const next=!multi?[item]:chosen.includes(item)?chosen.filter(c=>c!==item):[...chosen,item]
    setCut(next[0]);setExtra(next.slice(1));setError('');setPlan(null)
  }
  const parts=plan?.split||(cut&&!extra.length&&catalog.minimum===1?[
    {label:catalog.near,value:cut.near,features:cut.left,atoms:cut.atoms[0]},
    {label:catalog.far,value:cut.far,features:cut.right,atoms:cut.atoms[1]}]:null)
  return <Modal wide title={'调整切分位置 · '+row.id+' · '+column.label} pending={!!busy} onClose={cancel}>
    <div className="ws-cut">
      {catalog?<div className="ws-cut-grid">
        <section>
          <h3>{catalog.linked?'重新选择两个变量之间的切分位置':'拆分为相连变量'}</h3>
          <p>星号连接母核。点击键上的编号比较切法，颜色对应下方片段。</p>
          {!multi&&catalog.choices.some(c=>c.left.rings||c.right.rings)&&
            <label>归属偏好<select value={goal} disabled={!!busy}
              onChange={e=>{setGoal(e.target.value);setPlan(null);setCut(null);setError('')}}>
              {Object.entries(catalog.goals).map(([id,label])=>
                <option key={id} value={id}>{id==='none'?'不限定位置':label}</option>)}
            </select></label>}
          {goal!=='none'&&<small>{matches.length?'符合条件的切分位置 '+matches.map(c=>catalog.choices.indexOf(c)+1).join('、'):
            '没有符合条件的切分位置，请调整偏好。'}</small>}
          <label><input type="checkbox" checked={multi} disabled={!!busy||catalog.minimum>1}
            onChange={e=>{setGoal('none');setMulti(e.target.checked);setExtra([]);setPlan(null);setError('')}}/>多键连续拆分</label>
          {multi&&<small>已选 {chosen.length} 条键，至少选择 {catalog.minimum} 条。再次点击可取消，预览时按母核向外排序，分支分别标明上游变量。</small>}
          <div className="ws-bonds">
            <img alt="切分位置候选图" src={'data:image/png;base64,'+catalog.image}/>
            <Highlight catalog={catalog} parts={parts}/>
            {catalog.choices.map((item,i)=><button key={item.bond} disabled={!!busy||!matches.includes(item)} aria-pressed={chosen.includes(item)}
              aria-label={'选择切分位置 '+(i+1)} onClick={()=>select(item)}
              style={{left:item.x+'%',top:item.y+'%'}}>{i+1}</button>)}
          </div>
          <div className="ws-buttons">
            {catalog.choices.map((item,i)=><button key={item.bond} className="ws-pill" disabled={!!busy||!matches.includes(item)}
              aria-pressed={chosen.includes(item)} onClick={()=>select(item)}>切分位置 {i+1}</button>)}
          </div>
          {parts&&<div className="ws-segments">{parts.map((p,i)=>
            <div className="ws-part" key={p.label} style={{borderTop:'4px solid '+palette[i%palette.length]}}>
              <strong>{p.label} · {p.branched?'接 '+p.parent:i===0?'靠近母核':i===parts.length-1?'远离母核':'中间连接段'}</strong>
              <Mol smiles={p.value} substituent alt={i===0?'近端片段':i===parts.length-1?'远端片段':'中间片段'}/>
              <Description stats={p.features}/>
            </div>)}</div>}
          {catalog.minimum===1&&<details><summary>比较全部切法的环和羰基归属</summary>
            {catalog.choices.map((item,i)=><div className="ws-difference" key={item.bond}>
              <button className="ws-pill" disabled={!!busy||!matches.includes(item)} onClick={()=>select(item)}>切分位置 {i+1}</button>
              <span>{catalog.near} <Description stats={item.left}/></span>
              <span>{catalog.far} <Description stats={item.right}/></span>
            </div>)}
          </details>}
        </section>
        <section>
          <h3>应用范围</h3>
          {[['one','只改当前编号 '+row.id],['identical','同一通式下取值完全相同的分子'],
            ['proximal','同一通式下近端片段相同、切分位置唯一的分子'],
            ['group','当前通式全部编号'],['all','跨全部通式检查同名变量']].map(([key,label])=>
            <label key={key}><input type="radio" name="ws-scope" checked={scope===key} disabled={!!busy}
              onChange={()=>{setScope(key);setPlan(null);setError('')}}/>{label}</label>)}
          <p>跳过已锁定分子。{scope==='all'?'逐图核对同名位置、切分与还原。':'仅限当前通式。'}{['all','group'].includes(scope)&&'优先匹配示范近端，其他片段仅在切法唯一时纳入。'}</p>
          {!multi&&matches.length>0&&<ChemicalAdvice key={goal} enabled={catalog.agent} path={path} busy={busy} setBusy={setBusy}
            target={{line,group,slot,goal}} basis={catalog.basis}
            options={catalog.choices.map((c,i)=>({id:c.bond,label:'切分位置 '+(i+1)}))}
            choose={(i,s)=>{setMulti(false);setCut(catalog.choices[i]);setExtra([]);setScope(s);setPlan(null);setError('')}}/>}
          {plan?<div className="ws-impact">
            <strong>将调整 {plan.changes.length} 条 · 跳过 {plan.skipped.length} 条</strong>
            {plan.changes.length>8?<details><summary>查看调整编号（{plan.changes.length}）</summary>
              <p>{plan.changes.map(c=>c.id).join('、')}</p></details>:<p>调整编号 {plan.changes.map(c=>c.id).join('、')}</p>}
            {plan.fork&&<p className="v2-warn">为保留其他分子的原有切分位置，所选编号将另建一组通式。</p>}
            {plan.skipped.length>0&&<details open className="ws-skipped"><summary>跳过原因</summary>
              {plan.skipped.map(s=><p key={(s.group||group)+s.id}>{s.group&&s.group+' · '}{s.id} · {s.reason}</p>)}</details>}
            <details><summary>调整后的通式和逐条取值</summary>
              {plan.applied.map(a=><div key={a.name}><strong>{a.name} · {a.count} 条</strong><Mol smiles={a.core} alt="调整后的通式"/></div>)}
              {plan.changes.map(c=><div key={c.id} className="ws-change"><b>{c.id}</b>
                {c.values.map((value,i)=><Mol key={i} compact smiles={value} substituent/>)}</div>)}
            </details>
            <SaveImpact item={plan.strict}/>

          </div>:null}
        </section>
      </div>:!error&&<Busy>正在读取可用切分位置…</Busy>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">
        {plan&&<strong>调整 {plan.changes.length} 条 · 跳过 {plan.skipped.length} 条{plan.fork?' · 另建一组通式':''}</strong>}
        {busy&&<Busy>{busy}</Busy>}
        <button className="button secondary" onClick={cancel} disabled={!!busy}>取消</button>
        {plan?<button className="button primary" disabled={!!busy} onClick={save}>确认切分并另存新版</button>:
          <button className="button primary" disabled={!cut||chosen.length<catalog.minimum||!!busy} onClick={preview}>预览调整影响</button>}
      </div>
    </div>
  </Modal>
}

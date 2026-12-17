import React,{useEffect,useState} from 'react'
import {api} from '../api'
import {Busy, Modal, Mol} from '../common'
import {applyConfirmedChange, SaveImpact, usePreviewTicket} from '../Stage1Save'

export default function CutDialog({workspace,row,column,onClose}) {
  const {root,state:{version},refresh}=workspace
  const revision=version.revision.id
  const path=root+'/revisions/'+revision+'/workspace/cuts'
  const [catalog,setCatalog]=useState(null)
  const [cut,setCut]=useState(null)
  const [scope,setScope]=useState('one')
  const [plan,setPlan]=useState(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState('')
  const line=row.line,group=column.group,slot=column.slot
  usePreviewTicket(plan?.preview_id)
  useEffect(()=>{
    const controller=new AbortController()
    const {signal}=controller
    api(path,{method:'POST',body:{line,group,slot},signal}).then(data=>{
      if(!signal.aborted)setCatalog(data)
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,group,line,slot])
  async function preview() {
    setError('');setBusy('正在逐条还原并检查影响…')
    try {setPlan(await api(path+'/preview',{method:'POST',body:{line,group,slot,bond:cut.bond,scope}}))}
    catch(e){setError(e.message)}
    finally{setBusy('')}
  }
  async function save() {
    setBusy('正在创建新版本…');setError('')
    try {
      await applyConfirmedChange(root,revision,plan.preview_id)
      onClose()
      await refresh('check')
    } catch(e) {setError(e.message)}
    finally {setBusy('')}
  }
  const select=item=>{setCut(item);setError('');setPlan(null)}
  const back=()=>{if(!busy)onClose()}
  return <Modal wide title={'调整切口 · '+row.id+' · '+column.label} pending={!!busy} onClose={back}>
    <div className="ws-cut">
      {catalog?<div className="ws-cut-grid">
        <section>
          <h3>{catalog.linked?'重新选择两个变量之间的切口':'拆分为相连变量'}</h3>
          <p>星号连接母核。点击图上的编号选择一条键，可在下面比较两侧片段。</p>
          <div className="ws-bonds">
            <img alt="切口候选图" src={'data:image/png;base64,'+catalog.image}/>
            {catalog.choices.map((item,i)=><button key={item.bond} disabled={!!busy} aria-pressed={item===cut}
              aria-label={'选择切口 '+(i+1)} onClick={()=>select(item)}
              style={{left:item.x+'%',top:item.y+'%'}}>{i+1}</button>)}
          </div>
          <div className="ws-buttons">
            {catalog.choices.map((item,i)=><button key={item.bond} className="ws-pill" disabled={!!busy}
              aria-pressed={item===cut} onClick={()=>select(item)}>切口 {i+1}</button>)}
          </div>
          {cut&&<div className="ws-pair">
            <div><strong>{catalog.near} · 靠近母核</strong><Mol smiles={cut.near} substituent alt="近端片段"/></div>
            <div><strong>{catalog.far} · 远离母核</strong><Mol smiles={cut.far} substituent alt="远端片段"/></div>
          </div>}
        </section>
        <section>
          <h3>应用范围</h3>
          {[['one','只改当前编号 '+row.id],['identical','同一通式下取值完全相同的分子'],
            ['proximal','同一通式下近端片段相同、切口唯一的分子']].map(([key,label])=>
            <label key={key}><input type="radio" name="ws-scope" checked={scope===key} disabled={!!busy}
              onChange={()=>{setScope(key);setPlan(null);setError('')}}/>{label}</label>)}
          <p>已锁定的分子会保留原归属。范围只涉及当前通式，不更改其他通式。</p>
          {plan?<div className="ws-impact">
            <strong>将调整 {plan.changes.length} 条 · 跳过 {plan.skipped.length} 条</strong>
            <p>调整编号 {plan.changes.map(c=>c.id).join('、')}</p>
            {plan.fork&&<p className="v2-warn">为保留其他分子的原有切口，所选编号将另建一组通式。</p>}
            {plan.skipped.length>0&&<details open><summary>跳过原因</summary>
              {plan.skipped.map(s=><p key={s.id}>{s.id} · {s.reason}</p>)}</details>}
            <details><summary>调整后的通式和逐条取值</summary>
              <Mol smiles={plan.core} alt="调整后的通式"/>
              {plan.changes.map(c=><div key={c.id} className="ws-change"><b>{c.id}</b>
                <Mol compact smiles={c.near} substituent/><Mol compact smiles={c.far} substituent/></div>)}
            </details>
            <SaveImpact item={plan.strict}/>

          </div>:<p>预览只进行本机核算，取消后当前稿不变。</p>}
        </section>
      </div>:!error&&<Busy>正在读取可用切口…</Busy>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">
        {busy&&<Busy>{busy}</Busy>}
        <button className="button secondary" onClick={back} disabled={!!busy}>取消</button>
        {plan?<button className="button primary" disabled={!!busy} onClick={save}>确认切口并保存新版本</button>:
          <button className="button primary" disabled={!cut||!!busy} onClick={preview}>预览调整影响</button>}
      </div>
    </div>
  </Modal>
}

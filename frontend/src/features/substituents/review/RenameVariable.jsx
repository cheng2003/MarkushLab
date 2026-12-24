import React,{useState} from 'react'
import {api} from '../../../services/api'
import {VariableConflicts} from '../../formulas/VariableConflicts'
import {Busy,Modal,Mol} from '../../../components/WorkbenchUi'
import {applyConfirmedChange,SaveImpact,usePreviewTicket} from '../../revisions/RevisionSave'

export default function RenameVariable({workspace,column,path,onClose}) {
  const [label,setLabel]=useState(column.label)
  const [plan,setPlan]=useState(null)
  const [conflict,setConflict]=useState(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  usePreviewTicket(plan?.preview_id)
  async function submit(e) {
    e.preventDefault()
    setBusy(true);setError('')
    try {
      if(!plan) {
        const body={group:column.group,slot:column.slot,label:label.trim()}
        setPlan(await api(path+'/rename',{method:'POST',body}))
      } else {
        await applyConfirmedChange(workspace.root,workspace.state.version.revision.id,plan.preview_id)
        onClose()
        await workspace.refresh(workspace.cursor.step)
      }
    } catch(e){
      if(e.detail?.code==='rename_name_conflict')setConflict(e.detail)
      else setError(e.message)
    }
    finally{setBusy(false)}
  }
  return <Modal title="变量改名" pending={busy} onClose={()=>{if(!busy)onClose()}}>
    <form className="ws-export" onSubmit={submit}>
      <strong>{column.group} · 当前名称 {column.label}</strong>
      <label>新名称<input type="text" autoFocus maxLength={12} value={label} disabled={busy}
        onChange={e=>{setLabel(e.target.value);setPlan(null);setError('')}}/></label>
      <small>例如 Ra、L1 或环A。只修改本图取代位的显示名称，保留原连接端和已分配取值。</small>
      {plan&&<div className="ws-impact">
        <Mol smiles={plan.core} xSites={plan.x_sites} alt="改名后的通式"/>
        <strong>涉及 {plan.ids.length} 条输入</strong>
        <details><summary>查看编号</summary>{plan.ids.join('、')}</details>
        <SaveImpact item={plan.strict}/>
      </div>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">
        <button type="button" className="button secondary" onClick={onClose} disabled={busy}>取消</button>
        <button type="submit" className="button primary" disabled={busy||!label.trim()||label.trim()===column.label}>
          {busy?<Busy>正在核算…</Busy>:plan?'确认改名并保存新版本':'预览变量改名'}</button>
      </div>
    </form>
    {conflict&&<VariableConflicts review={conflict} onBack={()=>setConflict(null)}/>}
  </Modal>
}

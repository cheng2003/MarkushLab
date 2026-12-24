import React,{useState} from 'react'
import {api} from '../../../services/api'
import {Busy,Modal} from '../../../components/WorkbenchUi'
import {SaveImpact} from '../../revisions/RevisionSave'
import {useReviewChange} from './useReviewChange'

export default function RowChange({workspace,row,events,openRecovery}) {
  const [action,setAction]=useState(null)
  const [plan,setPlan]=useState(null)
  const close=()=>{setAction(null);setPlan(null)}
  const {preview,save,busy,error,cancel}=useReviewChange(workspace,close,plan?.preview_id)
  const path=workspace.root+'/revisions/'+workspace.state.version.revision.id+'/workspace/assignments/row-preview'
  function start(label,operation,group,pair=[]) {
    setAction(label)
    preview('正在核对原分子和整稿…',()=>api(path,{method:'POST',body:{line:row.line,group,operation,pair}}),setPlan)
  }
  const release=row.disposition==='excluded'?'取消排除':'重新匹配'
  return <>
    {events.map(e=><button className="button secondary small" key={e.token} onClick={()=>openRecovery([e])}>
      {e.disposition==='undo'?'恢复拆分示例':'取消排除'}{events.length>1&&' · '+(e.group||'未知')}</button>)}
    {row.recoverable&&(!events.length||row.disposition==='undo')&&<button className="button secondary small" onClick={()=>start(release,row.disposition,row.candidate_groups[0])}>{release}</button>}
    {row.swaps?.map(pair=>{
      const reset=row.restores?.some(p=>p.join()===pair.join())
      const joint=Object.keys(row.cells).some(k=>k.endsWith('/'+pair.map(n=>'R'+n).join('+')))
      const label=(reset?'恢复默认 · ':'')+'交换 '+pair.map(n=>'R'+n).join('、')+(joint?' 连接端':'')
      return <button className="button secondary small" key={label} onClick={()=>start(label,'swap',row.groups[0],pair)}>{label}</button>
    })}
    {action&&<Modal title={row.id+' · '+action} pending={!!busy} onClose={cancel}>
      <div className="ws-export">
        {busy&&<Busy>{busy}</Busy>}
        {error&&<p className="field-error" role="alert">{error}</p>}
        {plan&&<><strong>{plan.explanation}</strong><p>仅调整编号 {row.id}。请核对整稿变化，确认后保存新版本。</p>
          <SaveImpact item={plan.strict}/></>}
        <div className="modal-footer">
          <button className="button secondary" disabled={!!busy} onClick={cancel}>取消</button>
          <button className="button primary" disabled={!!busy||!plan}
            onClick={()=>save(plan.preview_id,'正在保存…',()=>setPlan(null))}>确认并保存新版本</button>
        </div>
      </div>
    </Modal>}
  </>
}

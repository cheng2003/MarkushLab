import { initialRecoverySelection, recoverySelection } from './recoverySelection'
import React,{useState} from 'react'
import {api} from '../../../services/api'
import {atomList} from './reviewReason'
import AssignmentFragment from './AssignmentFragment'
import {Busy,Modal,Mol} from '../../../components/WorkbenchUi'
import {SaveImpact,planBlocked} from '../../revisions/RevisionSave'
import {useReviewChange} from './useReviewChange'

export function CandidatePositions({term,position,onChoose}){
  if(!term?.mapping_examples?.length)return null
  return <div className="ws-guide">
    <strong>{term.equivalence_reason==='adjacent_ring'?'同一环有两种等价定位':
      (term.alignment==='equivalent'?'对称等价位置':'映射不唯一')+' · '+term.mapping_count+' 种位置'}</strong>
    <p>原图有多个满足同一取值的落点。{term.mapping_count>term.mapping_examples.length?'仅列前三种。':''}点击候选对照原图，不改变归属。</p>
    {term.mapping_examples.map((example,i)=><button type="button" className="ws-pill" key={i} aria-pressed={example===position}
      onClick={()=>onChoose(example===position?null:example)}>
      候选 {i+1} · 原子 {atomList(example.atom_indices)} · 连接端 {example.attachment_by_slot?
        Object.entries(example.attachment_by_slot).map(([s,a])=>
          (term.attachment_labels?.[s]||term.sites?.[term.slots?.indexOf(s)]||s)+' → 原子 '+(a+1)).join('、'):
        atomList(example.attachment_atoms)}</button>)}
  </div>
}

const outcomes={restored:'恢复原取值',matched:'重新匹配',pending:'回到待核',blocked:'未处理',kept:'保留',moved:'转移',unassigned:'待分配',renamed:'仅改名'}
const owners=list=>list?.join('、')||'待分配'
export function Changes({changes}){
  if(!changes?.length)return <p>没有编号变更。</p>
  return <div className="ws-routing">
    <table aria-label="操作前后编号去向"><thead><tr><th>编号</th><th>操作前</th><th>操作后</th><th>处理结果</th></tr></thead>
      <tbody>{changes.map(c=><tr key={c.line}>
        <td>{c.id}<small>原表第 {c.line} 行</small></td><td>{owners(c.before)}</td><td>{owners(c.after)}</td>
        <td><b className={['blocked','unassigned','pending'].includes(c.result)?'v2-warn':''}>{outcomes[c.result]}</b>
          {c.reason&&<small>{c.reason}</small>}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

function switchSet(current,key){
  const next=new Set(current)
  if(!next.delete(key))next.add(key)
  return next
}

export function StereoOptions({rows,preference,busy,error,submit,onClose}){
  const options=rows.filter(r=>r.stereo_only||Object.hasOwn(preference.records,r.line))
  const [scope,setScope]=useState(options.length?'records':'project')
  const [picked,setPicked]=useState(new Set())
  const [action,setAction]=useState('skip')
  const single=scope==='records'
  const eligible=options.filter(r=>action==='inherit'||r.stereo_only)
  const selected=eligible.filter(r=>picked.has(r.line))
  const affected=options.filter(r=>r.stereo_only&&(single?picked.has(r.line):
    !Object.hasOwn(preference.records,r.line)&&(scope==='batch'||preference.inherit)))
  const skip=action==='skip'
  const changed=affected.filter(r=>(r.status==='skipped')!==(action==='inherit'?
    single?preference.skip:preference.project:skip))
  function chooseScope(s){
    setScope(s)
    if(s==='project'&&action==='inherit')setAction('show')
  }
  return <Modal title="构型提醒范围" onClose={busy?()=>{}:onClose} pending={busy}>
    <div className="ws-export">
      <p>仅影响已还原且唯一提醒为未标构型的记录。真实构型冲突、计算异常及其他待核项仍显示。项目成员和 Word 同步。</p>
      <div className="ws-buttons">{[['records','选定记录'],['batch','本批'],['project','整个项目']].map(([s,label])=>
        <button className="ws-pill" key={s} disabled={busy} aria-pressed={scope===s} onClick={()=>chooseScope(s)}>{label}</button>)}</div>
      <small>单条设置优先，其次为批次，最后为项目。项目默认{preference.project?'跳过':'提醒'}，本批{preference.inherit?'沿用项目':preference.skip?'跳过':'提醒'}。</small>
      <label>设置为 <select aria-label="构型处理方式" disabled={busy} value={action} onChange={e=>setAction(e.target.value)}>
        <option value="skip">无需人工核对构型</option><option value="show">恢复构型提醒</option>
        {scope!=='project'&&<option value="inherit">{single?'取消单条设置，沿用本批':'取消本批设置，沿用项目'}</option>}
      </select></label>
      {single&&<>
        <div className="ws-buttons"><button className="text-button" disabled={busy} onClick={()=>setPicked(new Set(eligible.map(r=>r.line)))}>全选可设置记录</button>
          <button className="text-button" disabled={busy} onClick={()=>setPicked(new Set())}>清空选择</button></div>
        <div className="ws-stereo-rows">{eligible.map(r=><label key={r.line}>
          <input type="checkbox" aria-label={'选择构型 '+r.id} disabled={busy} checked={picked.has(r.line)}
            onChange={()=>setPicked(switchSet(picked,r.line))}/>{r.id} · 原表第 {r.line} 行 · {r.status==='skipped'?'已跳过':r.stereo_only?'提醒':'其他待核'}
          <small>{Object.hasOwn(preference.records,r.line)?'单条设置':preference.inherit?'沿用项目':'沿用本批'}</small>
        </label>)}</div></>}
      {scope==='project'&&<p className="v2-warn">适用于本项目沿用默认设置的现有和后续批次。已明确设置的批次及单条保持原设置。</p>}
      <strong>{single?'已选 '+selected.length+' 条，':''}本批提醒将变化 {changed.length} 条</strong>
      {!!changed.length&&<div className="ws-stereo-rows">{changed.map(r=>r.id).join('、')}</div>}
      {error&&<p role="alert">{error}</p>}
      <div className="modal-footer"><button disabled={busy} className="button secondary" onClick={onClose}>取消</button>
        <button disabled={busy||single&&!selected.length} className="button primary"
          onClick={()=>submit(skip,scope,single?selected.map(r=>r.line):[],action==='inherit')}>确认设置</button></div>
    </div>
  </Modal>
}

export const eventName=item=>item.disposition==='undo'?'已撤回':'已排除'
export function ExceptionNote({item}){
  return <div className="ws-exception">
    <b>{eventName(item)} · {item.group||'原通式未知'}</b>
    <small>来源 {item.origin||'未知'} · 原表第 {item.line} 行 · 操作时间 {item.time?new Date(item.time*1000).toLocaleString():'未知'}</small>
    <small>原归属 {item.previous?owners(item.previous.map(p=>p.name)):'未知'}
      {item.target!==item.group&&' · 当前通式 '+(item.target||'无法定位')}</small>
    {!!item.previous?.some(p=>p.parts.length)&&<details>
      <summary>查看原取值</summary>
      {item.previous.map(p=><div key={p.name} className="drawing-terms">
        {p.parts.map((term,i)=><AssignmentFragment key={i} term={term}/>)}
      </div>)}
    </details>}
    {item.bring_back&&<small>一并恢复因撤回而空出的原通式。</small>}
    {!item.same&&<small>{item.target?'版本或证据已变，将重新匹配。':'请先核对或恢复原通式。'}</small>}
  </div>
}

export function Recovery({workspace,events,onClose}){
  const [plan,setPlan]=useState(null)
  const [picked, setPicked] = useState(() => initialRecoverySelection(events))
  const {preview,save,busy,error,cancel}=useReviewChange(workspace,onClose,plan?.preview_id)
  const path=workspace.root+'/revisions/'+workspace.state.version.revision.id+'/workspace/assignments/recover'
  const rows=new Map(workspace.state.batch.records.map(r=>[r.line,r]))
  const [query,setQuery]=useState('')
  const listed=events.filter(e=>!query.trim()||e.id===query.trim())
  const bulk = recoverySelection(events, listed, picked)
  const hidden=events.filter(e=>picked.has(e.token)&&!listed.includes(e))
  const duplicate=new Set(events.filter(e=>picked.has(e.token)).map(e=>e.line)).size!==picked.size
  return <Modal title="取消排除与恢复拆分示例" pending={!!busy} onClose={cancel} wide>
    <div className="ws-export">
      <p>只处理选中的原始行。原切法须经本版复核，无法验证的回到待核。已锁定和后续人工决定优先保留。</p>
      {!!busy&&<Busy>{busy}</Busy>}
      {error&&<p role="alert" className="field-error">{error}</p>}
      {!plan?<><div className="ws-buttons">
        {events.length>1&&<input type="search" aria-label="筛选恢复编号" placeholder="精确查恢复编号"
          value={query} disabled={!!busy} onChange={e=>setQuery(e.target.value)}/>}
              <button
                className="text-button"
                disabled={!!busy || !bulk.tokens.size}
                onClick={() => setPicked(bulk.tokens)}
              >
                {bulk.conflicts ? '全选无冲突行' : '全选当前列表'}
              </button>
        <button className="text-button" disabled={!!busy} onClick={()=>setPicked(new Set())}>清空选择</button>
        <span>已选 {picked.size} / {events.length} 条</span></div>
        {hidden.length>0&&<p className="v2-warn">本次还选中了筛选外的 {hidden.length} 条 · {hidden.map(e=>e.id).join('、')}</p>}
            {bulk.conflicts > 0 && (
              <p className="v2-warn">
                有 {bulk.conflicts} 行对应多张通式，请逐行选一张。全选会保留已单选的通式。
              </p>
            )}
        {!listed.length&&<p>没有符合编号的记录。</p>}
        <div className="ws-recovery-list">{listed.map(e=>{
          const row=rows.get(e.line)
          return <label key={e.token}><input type="checkbox" aria-label={'恢复 '+e.id+' '+(e.group||'未知')}
            disabled={!!busy} checked={picked.has(e.token)} onChange={()=>setPicked(switchSet(picked,e.token))}/>
            <strong>{e.id}</strong><Mol compact smiles={row?.raw||row?.key} alt={'原图 '+e.id}/><ExceptionNote item={e}/>
          </label>
        })}</div>
        {duplicate&&<p className="v2-warn">同一编号有多张通式的例外。每次为该编号选择一张通式。</p>}
      </>:<>
        <strong>恢复预览 · 已选 {picked.size} 条，确认前原稿不变</strong>
        {plan.changes?.some(c=>c.result==='pending')&&<p className="v2-warn">
          回到待核的编号会解除原例外，暂不计入已还原。保存后请在「异常与待核对」核对切口或重新匹配。
        </p>}
        <Changes changes={plan.changes}/>
        {plan.strict?<details><summary>整稿还原 {plan.strict.before} → {plan.strict.after} / {plan.strict.total}，查看具体影响</summary>
          <SaveImpact item={plan.strict}/></details>:<p>本次没有可恢复的记录，当前稿不变。</p>}
      </>}
      <div className="modal-footer">
        <button className="button secondary" disabled={!!busy} onClick={cancel}>取消</button>
        {plan?<><button className="button secondary" disabled={!!busy} onClick={()=>setPlan(null)}>重新选择</button>
          <button className="button primary" disabled={!!busy||!plan.preview_id||!plan.strict||planBlocked(plan.strict)}
            onClick={()=>save(plan.preview_id,'正在保存…',()=>setPlan(null))}>确认并保存新版本</button></>:
          <button className="button primary" disabled={!!busy||!picked.size||duplicate} onClick={()=>preview('正在按原始行逐条复核…',
            ()=>api(path,{method:'POST',body:{tokens:[...picked]}}),setPlan)}>预览恢复影响</button>}
      </div>
    </div>
  </Modal>
}

import React,{useEffect,useState} from 'react'
import {api} from '../../../services/api'
import {CandidatePositions} from './ReviewOptions'
import { ValueFigure } from '../ValueFigure'
import {VariableMap} from './VariableMap'
import {simpleFragmentName} from '../../formulas/FormulaSubstituents'
import {Busy,Modal,Mol} from '../../../components/WorkbenchUi'
import {SaveImpact} from '../../revisions/RevisionSave'
import {useReviewChange} from './useReviewChange'
import ChemicalAdvice,{Description} from '../../formulas/design/ChemicalAdvice'

export default function AssignmentDialog({workspace,row,group,scope,onClose}) {
  const {root,state:{version,batch}}=workspace
  const revision=version.revision.id
  const path=root+'/revisions/'+revision+'/workspace/assignments'
  const line=row.line
  const [packet,setPacket]=useState(null)
  const [picked,setPicked]=useState(null)
  const [focus,setFocus]=useState(line)
  const [lines,setLines]=useState([line])
  const [query,setQuery]=useState('')
  const [highlight,setHighlight]=useState(null)
  const [example,mark]=useState(null)
  const position=example?.term===highlight?example.position:null
  const formula=version.revision.data.groups.find(g=>g.name===group)
  const assigned=batch.records.find(record=>!record.problems.length&&Object.hasOwn(formula.assignments,record.id))
  const prefix=version.revision.data.groups.indexOf(formula)+'/'
  const [lock,setLock]=useState(false)
  const [plan,setPlan]=useState(null)
  const {busy,setBusy,error,setError,preview:loadPreview,save:commit,cancel}=useReviewChange(workspace,onClose,plan?.preview_id)
  useEffect(()=>{
    const controller=new AbortController()
    api(path,{method:'POST',body:{line,group},signal:controller.signal})
      .then(data=>{
        if(controller.signal.aborted)return
        // Preselect only visible entries in the family verified by the server.
        if(scope){
          const eligible=data.choices[0].rows.filter(r=>scope.has(r.line))
          if(eligible.length<=1000)setLines(eligible.map(r=>r.line))
        }
        setPacket(data)
      })
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,line,group,scope])
  const members=packet?.choices[0].rows||[]
  const record=batch.records.find(r=>r.line===focus)
  const matches=query.trim()?members.filter(r=>r.id===query.trim()):members
  const all=members.length>0&&lines.length===members.length
  function reset(){setPlan(null);setError('')}
  function pick(i,scope){
    reset();setPicked(i)
    const terms=packet.choices[i].rows.find(r=>r.line===focus)?.terms||[]
    const different=terms.filter((term,n)=>packet.choices.some(option=>{
      const other=option.rows.find(r=>r.line===focus)?.terms[n]
      return other?.value!==term.value||other?.text!==term.text
    }))
    setHighlight(different.find(t=>t.alignment==='unique'&&t.atom_indices?.length)||different[0]||terms[0]||null)
    if(scope)setLines(scope==='family'?members.map(r=>r.line):[line])
  }
  function submit(){
    if(plan)return commit(plan.preview_id,'正在保存新版本…',()=>setPlan(null))
    return loadPreview('正在逐条还原并核对整稿…',()=>api(path+'/preview',{
      method:'POST',body:{line,group,action:packet.choices[picked].id,lines,lock},
    }),setPlan)
  }
  return <Modal wide title={'选择拆分方式 · '+row.id} pending={!!busy} onClose={cancel}>
    <div className="ws-cut ws-assignment">
      {packet?<div className="ws-cut-grid">
        <section>
          <h3>逐项比较 · {record.id}</h3>
          <p>{packet.reason==='有多种可回拼的归属，请确认各位置的取值。'||!packet.reason?
            '各方案均可还原原分子，请选择取代基对应的位置。':packet.reason}</p>
          <div className="ws-pair"><div><strong>原始结构</strong>
            <Mol smiles={record.raw||record.key} atoms={highlight?.atom_indices}
              ownership={{atoms:(position||highlight)?.atom_indices,attachments:(position||highlight)?.attachment_atoms}} alt="候选对应原图"/></div>
            <div><strong>{group}</strong><VariableMap workspace={workspace} group={formula} active={highlight?.slots.map(s=>prefix+s)||[]}
              onChoose={key=>{
                const term=packet.choices[picked??0].rows.find(r=>r.line===focus).terms.find(t=>t.slots.some(s=>prefix+s===key))
                setHighlight(term||null)
              }}/></div></div>
          <CandidatePositions term={highlight} position={position} onChoose={position=>mark({term:highlight,position})}/>
          {highlight&&!highlight.mapping_examples&&<small>{highlight.alignment==='unique'?'已高亮原图对应原子':'位置映射不唯一或无独立原子，未推测高亮。'}</small>}
          <div className="ws-options">{packet.choices.map((option,i)=><div className="ws-option" key={option.id} data-selected={picked===i}>
            <label><input type="radio" name="ws-assignment" disabled={!!busy} checked={picked===i} onChange={()=>pick(i)}/>
              方案 {i+1}</label>
            <div className="ws-segments">{option.rows.find(r=>r.line===focus).terms.map((t,n)=>
              <button className="ws-part" aria-pressed={highlight===t} key={n} onClick={()=>setHighlight(t)}>
                <strong>{t.sites.join(' / ')}</strong>
                            {t.kind === 'fragment' && !t.text ? (
                              <>
                                <ValueFigure item={t} alt={t.sites.join(' / ') + ' 取值'} />
                                <span>{simpleFragmentName(t.value)}</span>
                              </>
                            ) : (
                              <span>{t.text || t.value}</span>
                            )}
                            <Description stats={t.features} />
                            <small>同位取值已有 {t.known} 条</small>
              </button>)}</div></div>)}</div>
        </section>
        <section>
          <h3>应用范围</h3>
          <p>{scope?'已选 '+lines.length+' 条，共 '+members.length+' 条可按同一方式处理。可取消勾选，单独调整。':'点编号查看，勾选后一起调整。'}</p>
          {scope&&<>
            <p>这里只合并整组候选拆分方式相同的编号，已锁定的编号保持原样。若要按完整片段批选，请在通式设计中{assigned?'从已分配的 '+assigned.id+' 编辑当前通式':'导入或绘制通式'}并预览。</p>
            <button type="button" className="text-button" disabled={!!busy}
              onClick={()=>{cancel();workspace.navigate({step:'design',line:assigned?.line})}}>返回通式设计按完整片段批选</button>
          </>}
          {members.length>2&&<div className="input-find">
            {members.length>8&&<input aria-label="查找可同时处理的编号" type="search" value={query}
              onChange={e=>setQuery(e.target.value)} placeholder="精确查编号"/>}
            {!query.trim()&&members.length<=1000&&<button className="text-button" type="button" disabled={!!busy}
              onClick={()=>{reset();setLines(all?[line]:members.map(r=>r.line))}}>
              {all?'只选当前编号 '+row.id:'全选这 '+members.length+' 条'}</button>}
          </div>}
          {!matches.length&&<small>此编号不在可同时处理的范围内。</small>}
          <div className="ws-buttons ws-member-list">{matches.map(r=><label key={r.line}>
            <input type="checkbox" checked={lines.includes(r.line)} disabled={r.line===line||!!busy}
              aria-label={'同时处理 '+r.id} onChange={e=>{
                reset();setLines(e.target.checked?[...lines,r.line]:lines.filter(n=>n!==r.line))
              }}/>
            <button className="ws-pill" aria-pressed={focus===r.line}
              onClick={()=>{setFocus(r.line);setHighlight(null)}}>{r.id}</button></label>)}</div>
          <label><input type="checkbox" checked={lock} disabled={!!busy}
            onChange={e=>{reset();setLock(e.target.checked)}}/>锁定本次拆分结果</label>
          <ChemicalAdvice enabled={packet.agent} path={path} target={{line,group}} busy={busy} setBusy={setBusy}
            options={packet.choices.map((c,i)=>({id:c.id,label:'方案 '+(i+1)}))} choose={pick}/>
          {plan&&<div className="ws-impact"><strong>方案 {picked+1} · 本次确认 {plan.strict.applied_ids.length>8?
              plan.strict.applied_ids.length+' 条':plan.strict.applied_ids.join('、')}</strong>
            {plan.strict.applied_ids.length>8&&<details><summary>查看本次确认的编号</summary>
              <p>{plan.strict.applied_ids.join('、')}</p></details>}
            {lock&&<p>保存后将锁定所选编号。</p>}
            <SaveImpact item={plan.strict}/></div>}
        </section>
      </div>:!error&&<Busy>正在重新核对可用切法…</Busy>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">
        <strong>{picked!==null?'方案 '+(picked+1)+' · ':''}已选 {lines.length} 条{query.trim()&&lines.some(n=>!matches.some(r=>r.line===n))?'（含筛选外编号）':''}{lock?' · 保存后锁定':''}</strong>
        {busy&&<Busy>{busy}</Busy>}
        <button className="button secondary" disabled={!!busy} onClick={cancel}>取消</button>
        <button className="button primary" disabled={!!busy||picked===null} onClick={submit}>
          {plan?'确认拆分并保存新版本':'预览拆分影响'}</button>
      </div>
    </div>
  </Modal>
}

import AssignmentFragment from './AssignmentFragment'
import Value from './VariableValue'
import {needsAttention,ports,isLinked,reviewReason} from './reviewRows'
import React, {useEffect,useState} from 'react'
import {Scissors,PenLine,Layers} from 'lucide-react'
import {api,issueName} from '../../../services/api'
import {Mol} from '../../../components/WorkbenchUi'
import InputAssignmentTrace from './InputAssignmentTrace'
import {MoreActions} from '../../revisions/DraftAccess'
import RowChange from './RowChange'
import {CandidatePositions,ExceptionNote} from './ReviewOptions'
import {VariableMap} from './VariableMap'
import {atomList,reviewGuide} from './reviewReason'

export default function Inspector({fragmentSets,onShowIssue,workspace,events,openRecovery,current,row,column,cell,item,onCut,onAssign,onRename,edit,highlight,setHighlight,choose,columns,nextIssue,peers}) {
  const {root,state:{version},navigate,refresh}=workspace
  const revision=version.revision.id
  const path=root+'/revisions/'+revision
  const [busy,setBusy]=useState(false)
  const [zoom,setZoom]=useState(1)
  const [marked,setMarked]=useState('both')
  const [candidate,setCandidate]=useState(null)
  const example=highlight===undefined&&candidate?.cell===cell?candidate?.position:null
  const guide=reviewGuide(current.code,current.status)
  const [failure,setFailure]=useState('')
  const activeDecision=version.assignment_decision_options?.find(o=>o.line===row.line)
  const canLock=activeDecision?.action==='lock'||(activeDecision?.action==='clear'&&current.locked)
  const groups=version.revision.data.groups
  const sourceGroup=groups.find(g=>g.name===column?.group)
  const reviewIssue=needsAttention(current)
  const stereo=current.stereo_only&&current.status!=='skipped'
  const readOnly=!!version.revision.reviewed_at
  const editable=!column?.joint&&item?.kind==='fragment'&&item.order.length>0&&!readOnly&&!current.locked&&!busy
  const canCut=editable&&(current.status==='verified'||current.fragment_review_only)&&(isLinked(item)||ports(item).length===1)
  // Other linked variables outside this verified network mean the
  // single-chain editor cannot safely revise the whole formula.
  const network=canCut&&fragmentSets?.find(f=>f.keys.includes(column.key)&&f.plans.some(plan=>
    plan.sources.some(s=>s.line===row.line)))
  const independent=network&&columns.some(c=>c.group===column.group&&!network.keys.includes(c.key)&&c.values.some(isLinked))
  const onDecide=async (action,lines)=>{
    setBusy(true)
    try {
      if(!await workspace.flushNavigation())return
      await api(path+'/assignment-decisions',{method:'POST',body:{action,lines}})
      await refresh('check')
    } finally {setBusy(false)}
  }
  const adjacent=item?.ring?.kind==='adjacent'
  const showEnds=marked==='ends'||(marked==='both'&&adjacent)
  const atoms=highlight!==undefined?highlight:(showEnds?cell?.attachments:cell?.atoms?.length?cell.atoms:cell?.attachments)
  const paired=highlight===undefined&&marked==='both'
  const ownership=example?{atoms:example.atom_indices,attachments:example.attachment_atoms}:paired?cell:null
  const activeSites=column?.joint?column.slots.map(s=>column.key.split('/')[0]+'/'+s):[column?.key]
  useEffect(()=>{setMarked('both');setCandidate(null)},[cell])
  return <aside className="ws-inspector v2-panel">
    <div className="v2-row"><h2>取代基与来源</h2><strong>{row.id||'行 '+row.line}</strong>
      {nextIssue&&<button className="button secondary small" onClick={()=>choose(nextIssue)}>下一条异常</button>}
      {canLock&&!readOnly&&<button className="ws-pill" disabled={busy}
        onClick={()=>{setFailure('');onDecide(activeDecision.action,[current.line]).catch(e=>setFailure(e.message))}}>
        {current.locked?'解除锁定':'锁定当前拆分结果'}</button>}
    </div>
    {failure&&<p role="alert" className="field-error">{failure}</p>}
    {current.status==='unassigned'&&peers.length>1&&<div className="ws-buttons">
      <span>对比原图与通式</span>
      {peers.map(r=><button className="ws-pill" key={r.line} aria-pressed={current===r}
        onClick={()=>choose(r,column?.key)}>{r.id}</button>)}
    </div>}
    {guide&&current.code!=='drawing_blocked'&&<div className="ws-guide"><strong>{guide[0]} · 原表第 {row.line} 行</strong><p>{guide[1]}</p></div>}
    {sourceGroup&&current.status!=='invalid'&&<div className="ws-compare-map">
      <small>{cell?'当前通式':'对照通式'} · {sourceGroup.name} {cell?' · '+column.label:''}</small>
      <VariableMap workspace={workspace} group={sourceGroup} active={activeSites} onChoose={key=>{
        const [number,site]=key.split('/')
        const c=columns.find(c=>c.key===key&&current.cells[key])||columns.find(c=>
          c.joint&&c.key.startsWith(number+'/')&&c.slots.includes(site)&&current.cells[c.key])||
          columns.find(c=>c.key===key||c.joint&&c.key.startsWith(number+'/')&&c.slots.includes(site))
        if(c)choose(current,c.key)
      }}/>
    </div>}
    <div className="ws-source">
      <div className="v2-zoom" style={{width:zoom*100+'%',height:zoom*100+'%'}}>
        <Mol smiles={row.problems.length?row.key:row.raw||row.key} atoms={atoms} ownership={ownership} alt={'原始分子 '+row.id}/>
      </div>
      <button aria-label={zoom===1?'放大原图':'还原原图'} onClick={()=>setZoom(zoom===1?1.65:1)}>{zoom===1?'放大':'还原'}</button>
    </div>
    {ownership&&(ownership.atoms?.length>0||ownership.attachments?.length>0)&&<small className={example?"ws-locations":"ws-locations sr-only"}>
      <b>{example?'候选位置 · ':''}片段原子 {atomList(ownership.atoms)}</b>
      <b>连接端 {atomList(ownership.attachments)}</b>
    </small>}
    <CandidatePositions term={cell} position={example} onChoose={position=>{setHighlight(undefined);setCandidate({cell,position})}}/>
    {!cell&&guide&&<small>当前无已核实的原子位置，图中仅标出通式变量。{current.candidates>0&&'可在候选拆分中对照实际位置。'}</small>}
    {cell&&!cell.mapping_examples?.length&&['limit','unavailable'].includes(cell.alignment)&&<small className="v2-warn">
      {cell.alignment==='limit'?'可能的位置太多，尚未核完':'没找到对应位置'}，请对照原分子核对。</small>}
    <div className="ws-buttons">
      {columns.length>1&&columns.filter(c=>current.cells[c.key]).map(c=><button className="ws-pill" key={c.key} aria-pressed={column===c}
        onClick={()=>choose(current,c.key)}>{c.label}</button>)}
      {!!cell?.attachments?.length&&<button className="text-button" onClick={()=>{
        setHighlight(undefined)
        setMarked(highlight!==undefined||!showEnds?'ends':adjacent?'fragment':'both')
      }}>{showEnds&&highlight===undefined?'显示片段':'定位连接端'}</button>}
      {adjacent&&cell?.attachment_by_slot&&item.ring.slots.map((slot,i)=>
        <button className="text-button" key={slot} onClick={()=>setHighlight([cell.attachment_by_slot[slot]])}>
          定位 {item.sites[i]||slot}</button>)}
    </div>
    {events.map(e=><ExceptionNote key={e.token} item={e}/>)}
    {!readOnly&&!current.locked&&<RowChange workspace={workspace} row={current} events={events} openRecovery={openRecovery}/>}
    {current.retained?.length>0&&<small>{current.code==='ownership_pending'?'新通式归属未核完':'新通式未匹配'}，已按原式还原 · {current.retained.join('、')}</small>}
    {current.input_centers&&<small title="原子序号按导入结构解析后的顺序，从 1 开始">原始手性 · {current.input_centers}</small>}
    {onShowIssue&&column&&!cell&&<p className="v2-warn">当前编号无 {column.label} 取值
      {reviewIssue&&<button className="text-button" onClick={onShowIssue}>查看此条异常</button>}</p>}
    {item&&<div className="ws-current"><Value item={item}/><div><b>{column.label}</b>
      {groups.length>1&&<small>{column.group}</small>}<small>本批 {new Set(item.lines).size} 条输入使用此值</small>
      {!column.joint&&column.slot.startsWith('R')&&!readOnly&&!editable&&<button className="text-button" disabled={busy}
        onClick={onRename}>变量改名</button>}
      {cell?.alignment==='ambiguous'&&<small className="v2-warn">有多个可能的位置，请对照原分子。</small>}</div></div>}
    {item?.direction&&<small>{item.direction}</small>}
    {item&&sourceGroup?.attachment&&<details>
      <summary>查看实际连接图 · 主图位置 {sourceGroup.attachment.landing.join('、')}</summary>
      <Mol smiles={sourceGroup.core} xSites={sourceGroup.x_sites} alt="该编号的具体连接图"/>
    </details>}
    {current.code!=='drawing_blocked'&&current.reasons.map(t=><p className="v2-warn" key={t}>{reviewReason(t,current,sourceGroup)}</p>)}
    {current.status==='skipped'&&<small>此编号已跳过构型提醒，原始记录仍保留。</small>}
    {[...row.problems,...(row.warnings||[])].filter(t=>current.status!=='skipped'||t!=='unspecified_stereo').map(t=><p className="v2-warn" key={t}>{issueName[t]||t}</p>)}
    {current.unplaced.map((t,i)=><div className="v2-warn" key={i}>{t.group} · 请核对片段位置<AssignmentFragment term={t.term}/></div>)}
    {!readOnly&&!current.locked&&['ambiguous','unconfirmed'].includes(current.status)&&current.candidate_groups.map(group=>
      <button className="button primary" key={group} onClick={()=>onAssign(group)}>选择拆分方式
        {current.candidates?' · '+current.candidates+' 种':''}{current.candidate_groups.length>1?' · '+group:''}</button>)}
    {current.locked&&<strong>当前分子的切分位置与取值已锁定</strong>}
    {editable&&<div className="ws-buttons ws-fragment-actions">
      {independent&&<>
        <p>当前通式还有独立连接基。要改切口，请编辑通式并重新预览，再查找 {row.id}。</p>
        <button className="button secondary small" onClick={()=>navigate({step:'design',line:row.line})}>返回通式设计重选切口</button>
      </>}
      {canCut&&!independent&&<button className="button secondary small" onClick={onCut}><Scissors size={14}/>
        {isLinked(item)?'调整切分位置':'拆分为多个变量'}</button>}
      <button className="button secondary small" onClick={()=>edit(false)}><PenLine size={14}/>编辑取代基</button>
      {(column.slot.startsWith('R')||!isLinked(item)&&ports(item).length===1)&&
        <MoreActions label="变量操作" side="up">
          {column.slot.startsWith('R')&&<button onClick={onRename}>变量改名</button>}
          {!isLinked(item)&&ports(item).length===1&&<button onClick={()=>edit(true)}><Layers size={14}/>设置下一级取代基</button>}
        </MoreActions>}
    </div>}
    {reviewIssue&&<>
      <p>{!guide&&{invalid:'先核对源文件中的编号与结构，修正后在新项目中导入。',
        unassigned:'对照母核与原图，检查外接位置和可变原子。可在原图上修改后整批试算。',
        unverified:'检查变量归属和连接端。建议先比较切分位置，再核对变动编号。',
        review:stereo?'请对照原始资料核实手性或双键构型。':'请核对原分子的连接位置和取值。'}[current.status]}</p>
      <div className="ws-buttons">
        {current.status==='invalid'&&<button className="button secondary small" onClick={()=>navigate({step:'import',line:row.line})}>查看输入清单</button>}
        {current.status!=='invalid'&&!stereo&&<button className="button secondary small"
          onClick={()=>navigate({step:'design',line:current.line,mode:workspace.cursor.mode})}>
          {workspace.cursor.mode==='representative'?'返回调整母核':workspace.cursor.mode==='auto'?'返回自动方案':'返回通式设计'}</button>}
      </div>
    </>}
    <InputAssignmentTrace line={row.line} path={path+'/input-traces/'+row.line} busy={busy}
      onHighlight={setHighlight} activeAtoms={highlight} onDecide={!readOnly&&!canLock?onDecide:undefined} inspector/>
  </aside>
}

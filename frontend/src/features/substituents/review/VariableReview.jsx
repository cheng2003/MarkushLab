import FragmentEvidence from './FragmentEvidence'
import {checkSummary,reviewLabels as statuses} from '../../../app/workspaceStatus'
import React,{useEffect,useMemo,useRef,useState} from 'react'
import {Download,LockKeyhole,Search,Scissors,PenLine,Layers} from 'lucide-react'
import {api,issueName} from '../../../services/api'
import {Busy,Mol,Modal} from '../../../components/WorkbenchUi'
import InputAssignmentTrace from './InputAssignmentTrace'
import {useStage1Save} from '../../revisions/RevisionSave'
import {fragmentEdits} from '../../structure-editor/fragmentEdits'
import {simpleFragmentName} from '../../formulas/FormulaSubstituents'
import MergeDialog from '../../formulas/design/MergeDialog'
import AssignmentDialog from './AssignmentDialog'
import CutDialog from './CutDialog'
import {SavedFragments} from './SavedFragments'
import {MoreActions} from '../../revisions/DraftAccess'
import VariableExport from './VariableExport'
import RowChange from './RowChange'
import Organize from './Organize'
import {CandidatePositions,ExceptionNote,Recovery,StereoOptions} from './ReviewOptions'
import {VariableMap} from './VariableMap'
import {atomList,reviewGuide} from './reviewReason'
import RenameVariable from './RenameVariable'

const modes=[['matrix','按化合物'],['gallery','取代基汇总与去重'],['issues','异常与待核对']]
function valueName(item) {
  const ring=item.ring
  if(!ring)return item.text||simpleFragmentName(item.value)
  const stereo=ring.stereo?'('+ring.stereo+')':ring.configurations?.join('、')
  return stereo?ring.label+' · '+stereo:ring.label
}
const needsAttention=r=>!['verified','skipped'].includes(r.status)
const exception=r=>r.disposition==='undo'?'已撤回':r.disposition==='excluded'?'已排除':null
const ports=item=>[...item.value.matchAll(/\[\*:(\d+)\]/g)].map(m=>Number(m[1]))
const isLinked=item=>/^R\d+=/.test(item.term)

function cellValue(byId,cell) {
  const item=byId.get(cell?.id)
  return cell?.orientation?{...item,...cell.orientation}:item
}

function Value({item}) {
  const ends=item.ring?.end_labels
  const label=ends?.length===2&&ends[0]!==ends[1]
    ? ends.map((name,i)=>{
        const configured=item.ring.configurations.find(s=>s.startsWith(name+' ('))
        return (i?'右 ':'左 ')+(configured||name)
      }).join(' · ')
    : valueName(item)
  return <div className="ws-value">
    {(!item.text||['single_bond','double_bond','triple_bond','hydrogen','repeat_zero'].includes(item.kind))&&<Mol compact smiles={item.ring?.figure||item.value} substituent monochrome alt="完整取代基"/>}
    {label&&<small>{label}</small>}
    {!item.ring&&item.sites.length>1&&<small>联合连接</small>}
  </div>
}

function editFragment({item,column,root,revision,openEditor,saveChange,refresh,nested}) {
  const linked=isLinked(item)
  const original=item.value
  const sites=item.order?.length?item.order:ports(item)
  const edits=fragmentEdits({root,revision,original,group:column.group,saveChange,
    confirmImpact:true,onSaved:()=>refresh('check')})
  const splitConfig=!linked&&sites.length===1?edits.split(sites[0]):null
  openEditor(original,async(replacement,check)=>{
    await edits.replace(replacement,check,linked?{linked_site:Number(column.slot.slice(1))}:{})
    await refresh('check')
  },{
    title:(nested?'设置下一级取代基':'编辑取代基')+' · '+column.label,
    direct:true,fragmentSites:sites,fragmentConnectionNote:item.direction,splitConfig,initialMode:nested?'split':'replace',
    cdxmlUrl:'/api/structure/cdxml?'+new URLSearchParams({smiles:original,substituent:'true'}),
    submitLabel:'检查修改影响',
    hint:'请保留全部连接端及键型。当前通式中引用该取值的编号为 '+item.ids.join('、')+'。修改后需核对原分子是否仍可还原。',
  })
}

// Only collapse headers. Edits, source references and port order belong to the concrete formula.
function matrixColumns(columns,groups) {
  const positions=new Map(groups.filter(g=>g.attachment).map(g=>[g.name,g.attachment]))
  const result=new Map()
  for(const c of columns){
    const attachment=positions.get(c.group)
    const key=attachment?JSON.stringify([attachment.rule,c.slot,c.label]):c.key
    if(!result.has(key))result.set(key,{key:c.key,label:c.label,group:c.group,members:[]})
    const landing=attachment?.landing.filter((_,i)=>c.slot==='R'+attachment.rule.ends[i].site)
    result.get(key).members.push({...c,landing:landing?.length?landing:null})
  }
  return [...result.values()]
}

function Matrix({columns,groups,rows,byLine,byId,current,active,choose,scale,issues,references}) {
  const scroll=useRef(null)
  const headers=useMemo(()=>matrixColumns(columns,groups),[columns,groups])
  useEffect(()=>{
    const panel=scroll.current
    const target=panel.querySelector('tr[aria-selected=true]')
    if(!target)return
    const top=target.offsetTop-panel.querySelector('thead').offsetHeight
    if(top<panel.scrollTop||target.offsetTop+target.offsetHeight>panel.scrollTop+panel.clientHeight)
      panel.scrollTop=top
  },[current.line,rows,scale])
  useEffect(()=>{
    const panel=scroll.current
    const cells=panel.querySelectorAll('thead th')
    const index=headers.findIndex(h=>h.members.some(c=>c.key===active))
    if(index<0)return
    const col=cells[index+(issues?3:2)]
    const fixed=cells[0].offsetWidth+cells[1].offsetWidth
    if(col.offsetLeft<panel.scrollLeft+fixed)panel.scrollLeft=index?col.offsetLeft-fixed:0
    else if(col.offsetLeft+col.offsetWidth>panel.scrollLeft+panel.clientWidth)
      panel.scrollLeft=col.offsetLeft+col.offsetWidth-panel.clientWidth
  },[active,headers,scale,issues])
  return <div className={'ws-table '+scale} ref={scroll}>
    <table aria-label="取代基结构矩阵">
      <thead><tr><th>编号</th><th>原始结构</th>{issues&&<th>待核原因</th>}
        {headers.map(h=><th key={h.key} className={h.members.some(c=>c.key===active)?'ws-active-column':undefined}>
          <strong>{h.label}</strong>{h.members.length>1?<small>{h.members.length} 种连接图</small>:
            references.has(h.group)&&<small title={h.group}>{references.get(h.group)}</small>}</th>)}</tr></thead>
      <tbody>{rows.map(row=>{
        const source=byLine.get(row.line)
        const select=()=>choose(row)
        const reason=exception(row)||(checkConnection(row)?'外接键待核':row.stereo_only?'构型待核':
          ({ambiguous:'待选切法',unconfirmed:'待选切法',unassigned:'未匹配',review:'待核对',invalid:'输入异常',unverified:'还原待核'})[row.status])
        return <tr key={row.line} aria-selected={current.line===row.line}>
          <td><button onClick={select} title={'原表第 '+row.line+' 行'}>{row.id||'行 '+row.line}{row.locked&&<LockKeyhole size={13}/>}
            {!issues&&needsAttention(row)&&<small className="v2-warn">{reason||statuses[row.status]}</small>}</button></td>
          <td><button aria-label={'核对原图 '+row.line} onClick={select}><Mol compact smiles={source.key?source.raw||source.key:null} alt="原始结构"/></button></td>
          {issues&&<td><button onClick={select} className="v2-warn">{exception(row)||statuses[row.status]}
            {issues&&<small>{(row.reasons[0]&&reviewReason(row.reasons[0],row))||issueName[source.problems[0]]||issueName[source.warnings?.[0]]}</small>}</button></td>}
          {headers.map(h=>{
            const matches=h.members.filter(c=>row.cells[c.key]?.length)
            const c=h.members.find(v=>row.missing.includes(v.key))||
              h.members.find(v=>row.candidate_groups.includes(v.group))||h.members[0]
            return <td key={h.key}>{matches.length?matches.flatMap(col=>row.cells[col.key].map((cell,i)=>
            <button key={col.key+'-'+i} aria-label={'核对 '+row.id+' '+col.label+' '+col.group} aria-pressed={current===row&&active===col.key}
              onClick={()=>choose(row,col.key,cell)}><Value item={cellValue(byId,cell)}/>
              {col.landing&&<small title={references.get(col.group)}>位置 {col.landing.join('、')}</small>}</button>)):
              <small>{row.missing.includes(c.key)?'未识别 · 待核对':!Object.keys(row.cells).length?'':
                row.candidate_groups.includes(c.group)?statuses[row.status]:
                Object.keys(row.cells).some(k=>k.split('/')[0]===c.key.split('/')[0])?'—':Object.keys(row.cells).length?<span className="ws-other" title="属于其他通式">—</span>:'—'}</small>}</td>
          })}
        </tr>
      })}</tbody>
    </table>
    {!rows.length&&<div className="ws-empty">没有符合筛选条件的输入。</div>}
  </div>
}

function Gallery({column,active,choose,rows,byLine,current,locked}) {
  const grid=useRef(null)
  useEffect(()=>{
    const target=grid.current.querySelector('.ws-origins [aria-pressed="true"]')
    if(!target)return
    // Reveal the active source inside its own long list, without moving
    // the whole window or resetting scroll on unrelated renders.
    const list=target.parentElement
    const rect=target.getBoundingClientRect(), box=list.getBoundingClientRect()
    if(rect.top<box.top||rect.bottom>box.bottom)list.scrollTop+=rect.top-box.top
    const tile=list.parentElement.getBoundingClientRect(), frame=grid.current.getBoundingClientRect()
    if(tile.top<frame.top||tile.bottom>frame.bottom)grid.current.scrollTop+=tile.top-frame.top
  },[current.line,active?.id,column?.key])
  const included=new Map(rows.map(r=>[r.line,r]))
  const items=column?.values.filter(v=>v.lines.some(line=>included.has(line)))||[]
  return <div className="ws-gallery" ref={grid}>
    {items.map(item=>{
      const matched=[...new Set(item.lines.filter(line=>included.has(line)))]
      const all=new Set(item.lines)
      const locks=[...all].filter(line=>locked.has(line)).length
      const show=line=>choose(included.get(line),column.key,item)
      return <section key={item.id} className={item.id===active?.id?'selected':''}>
        <button className="ws-tile" onClick={()=>show(matched.includes(current.line)?current.line:matched[0])}>
          <Value item={item}/><strong>本批 {all.size} 条 · 出现 {item.lines.length} 次</strong>
          {locks>0&&<small>含锁定 {locks} 条</small>}
          {matched.length!==all.size&&<small>筛选内 {matched.length} 条</small>}
          {!!item.pending.length&&<small className="v2-warn">{item.pending.length} 条待核对</small>}
        </button>
        <div className="ws-buttons ws-origins">{matched.map(line=><button key={line} className="ws-pill"
          aria-pressed={current.line===line&&item.id===active?.id} title={'原表第 '+line+' 行'+(locked.has(line)?' · 已锁定':'')}
          onClick={()=>show(line)}>{byLine.get(line).id}{locked.has(line)&&<LockKeyhole size={12} aria-label="已锁定"/>}</button>)}</div>
      </section>
    })}
    {!items.length&&<div className="ws-empty">该变量没有符合条件的取值。</div>}
  </div>
}

const externalBondIssue='结构外接键与已定义 R 位不一致。'
const checkConnection=r=>r.status==='review'&&r.rebuilt&&r.reasons.includes(externalBondIssue)
function reviewReason(reason,row,group){
  if(reason==='有多种可回拼的归属，请确认各位置的取值。')return '多种拆分都能还原，请核对取代基位置。'
  if(reason===externalBondIssue&&checkConnection(row)){
    const source=row.groups?.length===1?row.groups[0]:null
    return group&&source?'已按「'+source+'」还原。本次试拆的外接键与 R 位不一致。':'已还原 · 外接键待核对'
  }
  return reason
}

function Inspector({onShowIssue,workspace,events,openRecovery,current,row,column,cell,item,onCut,onAssign,onRename,edit,highlight,setHighlight,choose,columns,nextIssue,peers}) {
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
    {ownership&&(ownership.atoms?.length>0||ownership.attachments?.length>0)&&<small className="ws-locations">
      <b>{example?'候选位置 · ':''}片段原子 {atomList(ownership.atoms)}</b>
      <b>连接端 {atomList(ownership.attachments)}</b>
    </small>}
    <CandidatePositions term={cell} position={example} onChoose={position=>{setHighlight(undefined);setCandidate({cell,position})}}/>
    {!cell&&guide&&<small>当前无已核实的原子位置，图中仅标出通式变量。{current.candidates>0&&'可在候选拆分中对照实际位置。'}</small>}
    {cell&&!cell.mapping_examples&&['limit','unavailable'].includes(cell.alignment)&&<small className="v2-warn">
      {cell.alignment==='limit'?'映射搜索达到上限':'未能定位原子'}，请展开明细核对。</small>}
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
    {current.retained?.length>0&&<small>新通式未匹配，已按原式还原 · {current.retained.join('、')}</small>}
    {current.input_centers&&<small title="原子序号按导入结构解析后的顺序，从 1 开始">原始手性 · {current.input_centers}</small>}
    {onShowIssue&&column&&!cell&&<p className="v2-warn">当前编号无 {column.label} 取值
      {reviewIssue&&<button className="text-button" onClick={onShowIssue}>查看此条异常</button>}</p>}
    {item&&<div className="ws-current"><Value item={item}/><div><b>{column.label}</b>
      {groups.length>1&&<small>{column.group}</small>}<small>本批 {new Set(item.lines).size} 条输入使用此值</small>
      {!column.joint&&column.slot.startsWith('R')&&!readOnly&&!editable&&<button className="text-button" disabled={busy}
        onClick={onRename}>变量改名</button>}
      {cell?.alignment==='ambiguous'&&<small className="v2-warn">映射不唯一，请展开明细确认。</small>}</div></div>}
    {item?.direction&&<small>{item.direction}</small>}
    {item&&sourceGroup?.attachment&&<details>
      <summary>查看实际连接图 · 主图位置 {sourceGroup.attachment.landing.join('、')}</summary>
      <Mol smiles={sourceGroup.core} xSites={sourceGroup.x_sites} alt="该编号的具体连接图"/>
    </details>}
    {current.code!=='drawing_blocked'&&current.reasons.map(t=><p className="v2-warn" key={t}>{reviewReason(t,current,sourceGroup)}</p>)}
    {current.status==='skipped'&&<small>此编号已跳过构型提醒，原始记录仍保留。</small>}
    {[...row.problems,...(row.warnings||[])].filter(t=>current.status!=='skipped'||t!=='unspecified_stereo').map(t=><p className="v2-warn" key={t}>{issueName[t]||t}</p>)}
    {current.unplaced.map((t,i)=><p className="v2-warn" key={i}>{t.group} · 未定位片段 {t.term}</p>)}
    {!readOnly&&!current.locked&&['ambiguous','unconfirmed'].includes(current.status)&&current.candidate_groups.map(group=>
      <button className="button primary" key={group} onClick={()=>onAssign(group)}>选择拆分方式
        {current.candidates?' · '+current.candidates+' 种':''}{current.candidate_groups.length>1?' · '+group:''}</button>)}
    {current.locked&&<strong>当前分子的切分位置与取值已锁定</strong>}
    {editable&&<div className="ws-buttons ws-fragment-actions">
      {canCut&&<button className="button secondary small" onClick={onCut}><Scissors size={14}/>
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
      onHighlight={setHighlight} activeAtoms={highlight} onDecide={!readOnly&&!canLock?onDecide:undefined} locate/>
  </aside>
}

function ReviewBody({workspace,data,setData,path,openEditor,actions}) {
  const {root,state:{batch,version},cursor,navigate,refresh}=workspace
  const {confirmation,saveChange}=useStage1Save(root)
  const prefs=JSON.stringify(['review',workspace.actor,root,batch.id])
  const byLine=useMemo(()=>new Map(batch.records.map(r=>[r.line,r])),[batch])
  const {rows,variables,counts,stereo_preference:preference}=data
  const mute=preference.skip
  const locked=useMemo(()=>new Set(rows.filter(r=>r.locked).map(r=>r.line)),[rows])
  const events=data.exceptions||[]
  const [recovery,setRecovery]=useState(null)
  const showOptions=!!events.length
  const filteredEvents=kind=>events.filter(e=>e.disposition===kind)
  const isEvent=f=>f==='excluded'||f==='undo'
  const optional=rows.filter(r=>r.stereo_only).length
  const overrides=rows.filter(r=>r.stereo_only&&Object.hasOwn(preference.records,r.line)).length
  const [savingStereo,setSavingStereo]=useState(false)
  const [stereoError,setStereoError]=useState('')
  async function setStereo(skip,scope='batch',lines=[],reset=false){
    setSavingStereo(true)
    setStereoError('')
    try{
      const next=await api(path+'/stereo',{method:'PUT',body:{skip,scope,lines,reset,generation:preference.generation}})
      setData(next)
      setDialog('')
      setFilter('')
      if(mode==='issues'&&!next.rows.some(needsAttention))setMode('matrix')
    }catch(e){setStereoError(e.message)}
    finally{setSavingStereo(false)}
  }
  const [prior]=useState(()=>{
    try{return JSON.parse(sessionStorage.getItem(prefs))||{}}catch{return {}}
  })
  const same=prior.digest===data.digest
  const [mode,setMode]=useState(prior.mode==='issues'&&rows.every(r=>!needsAttention(r))?'matrix':prior.mode||'matrix')
  const [keyword,setKeyword]=useState(prior.keyword||'')
  const [filter,setFilter]=useState((isEvent(prior.filter)?filteredEvents(prior.filter).length:counts[prior.filter])?prior.filter:'')
  const [valueFilter,setValueFilter]=useState(()=>{
    if(same)return prior.valueFilter||''
    if(!prior.term)return ''
    const column=variables.find(c=>c.group===prior.group&&c.slot===prior.slot)
    const found=column?.values.filter(v=>v.term===prior.term)
    return found?.length===1?String(found[0].id):''
  })
  const [choice,setChoice]=useState(()=>{
    try {
      const target=JSON.parse(sessionStorage.getItem(JSON.stringify(['writing',workspace.actor,root,batch.id])+'.trace'))
      if(target&&target.line===cursor.line&&target.from===version.revision.id)return target
      const row=rows.find(r=>r.line===cursor.line)
      const match=variables.find(c=>c.group===prior.group&&c.slot===prior.slot&&
        (same||row?.cells[c.key]||row?.candidate_groups.includes(c.group)))
      return match&&prior.line===cursor.line?{key:match.key,id:same?prior.value:null}:null
    } catch {return null}
  })
  const [highlight,setHighlight]=useState()
  const [scale,setScale]=useState(prior.scale||'normal')
  const [assignment,setAssignment]=useState(null)
  const [dialog,setDialog]=useState('')
  const byId=useMemo(()=>new Map(variables.flatMap(c=>c.values.map(v=>[v.id,v]))),[variables])
  const origin=choice?.from===version.revision.id&&choice?.line===cursor.line&&
    ['document','scope','design'].includes(choice.step)?choice.step:null
  const editing=origin&&origin!=='design'?{...workspace,refresh:step=>refresh(step==='check'?origin:step)}:workspace
  const issues=rows.filter(needsAttention)
  const issueLines=new Set(issues.map(r=>r.line))
  const connections=issues.filter(checkConnection).length
  const stereoChecks=issues.filter(r=>r.stereo_only).length
  // A saved position or an explicit source link takes precedence over triage.
  const [initialIssue,setInitialIssue]=useState(()=>{
    const requested=workspace.reviewTarget?.current
    if(prior.digest||origin||version.revision.reviewed_at||
       (requested?.revision===version.revision.id&&requested.line===cursor.line))return null
    return issues.find(r=>r.status==='unassigned')||issues.find(r=>r.status==='unverified')||issues[0]||null
  })
  useEffect(()=>{
    if(!initialIssue)return
    if(initialIssue.line!==cursor.line)navigate({line:initialIssue.line})
    setInitialIssue(null)
  },[initialIssue])
  const current=initialIssue||rows.find(r=>r.line===cursor.line)||rows.find(r=>Object.keys(r.cells).length)||rows[0]
  const references=useMemo(()=>{
    const labels=new Map()
    let number=0
    for(const diagram of data.diagrams){
      if(!diagram.fixed&&data.diagrams.length>1)labels.set(diagram.name,'式（I-'+(++number)+'）')
    }
    return labels
  },[data.diagrams])
  const [focusOnly,setFocusOnly]=useState(()=>!!prior.focusOnly&&references.size>1&&!origin)
  const column=variables.find(c=>c.key===choice?.key)||variables.find(c=>current.cells[c.key])||
    variables.find(c=>current.candidate_groups.includes(c.group))||variables[0]
  const cells=current.cells[column?.key]||[]
  const cell=cells.find(c=>String(c.id)===valueFilter)||cells.find(c=>c.id===choice?.id)||cells[0]
  const item=cellValue(byId,cell)
  useEffect(()=>{
    try{sessionStorage.setItem(prefs,JSON.stringify({digest:data.digest,mode,keyword,filter,valueFilter,scale,
      line:current.line,group:column?.group,slot:column?.slot,value:cell?.id,focusOnly,
      term:column?.values.find(v=>String(v.id)===valueFilter)?.term}))}catch{}
  },[prefs,data.digest,mode,keyword,filter,valueFilter,scale,current.line,column,cell,focusOnly])
  useEffect(()=>{
    if(origin){
      setMode('matrix');setFilter('');setKeyword('');setValueFilter('')
      try{sessionStorage.removeItem(JSON.stringify(['writing',workspace.actor,root,batch.id])+'.trace')}catch{}
    }
  },[origin])
  const visible=useMemo(()=>rows.filter(r=>(
    (mode!=='issues'||needsAttention(r)||isEvent(filter))&&
    (!filter||(isEvent(filter)?events.some(e=>e.line===r.line&&e.disposition===filter):r.status===filter))&&
    (!keyword.trim()||r.id===keyword.trim())&&(!valueFilter||r.cells[column?.key]?.some(c=>String(c.id)===valueFilter))
  )),[rows,mode,keyword,filter,column,valueFilter,events])
  function choose(row,key,selected) {
    const next=key||(row.cells[column?.key]?column.key:Object.keys(row.cells)[0])||variables.find(c=>row.candidate_groups.includes(c.group))?.key
    if(next!==column?.key)setValueFilter('')
    setChoice({...(origin&&row.line===choice.line?choice:{}),key:next||column?.key,id:selected?.id})
    setHighlight(undefined)
    if(cursor.line!==row.line)navigate({line:row.line})
  }
  function switchMode(next) {
    if(keyword.trim()&&visible.length===1&&current!==visible[0])choose(visible[0],column?.key)
    setMode(next)
    if(next==='issues'&&['verified','skipped'].includes(filter))setFilter('')
  }
  function switchColumn(key) {
    choose(current,key)
  }
  const edit=nested=>editFragment({item,column,root,revision:version.revision.id,openEditor,saveChange,refresh:editing.refresh,nested})
  const active=mode==='gallery'?column?.key:null
  const pending=visible.filter(needsAttention).sort((a,b)=>Number(b.status==='unassigned')-Number(a.status==='unassigned'))
  const batchRows=pending.filter(r=>!r.locked&&['ambiguous','unconfirmed'].includes(r.status)&&
    current.candidate_groups.length===1&&r.candidate_groups.includes(current.candidate_groups[0]))
  const peers=pending.filter(r=>r.status==='unassigned')
  const displayColumns=useMemo(()=>focusOnly&&column?variables.filter(c=>c.group===column.group):variables,[focusOnly,column,variables])
  const nextIssue=pending.length&&(!pending.includes(current)||pending.length>1)?pending[(pending.indexOf(current)+1)%pending.length]:null
  useEffect(()=>{
    if((filter||valueFilter)&&(mode!=='issues'||isEvent(filter))&&!origin&&!visible.includes(current)&&visible.length){
      choose(visible[0],column?.key)
    }else if(mode==='issues'&&!origin&&!visible.includes(current)&&pending.length){
      choose(pending.find(row=>row.line>current.line)||pending[0],column?.key)
    }
  },[mode,current.line,filter,origin,visible,column])
  const gallery=useMemo(()=>{
    if(mode!=='gallery'||!column)return null
    const lines=new Set(visible.map(r=>r.line))
    const sources=new Set()
    let count=0
    for(const value of column.values){
      const matched=value.lines.filter(line=>lines.has(line))
      if(matched.length)count++
      for(const line of matched)sources.add(line)
    }
    return {count,sources}
  },[mode,column,visible])
  const summary=checkSummary({rows,counts:data.counts,outcome:version.job.result})
  return <>
    <div className="ws-checkbar" data-version={version.revision.id}>
      {origin&&<button className="button secondary small" onClick={()=>navigate({step:origin})}>
        {origin==='design'?'返回通式原位置':origin==='scope'?'返回范围概括原位置':'返回正文原位置'}</button>}
      <div className="v2-modebar">{modes.map(([key,label])=><button key={key} aria-pressed={mode===key}
        disabled={key==='issues'&&!issues.length} onClick={()=>switchMode(key)}>
          {key==='issues'?(issues.length?label+' '+issues.length:'无异常'):label}</button>)}</div>
      <div className="v2-stats">整稿还原 <b>{summary.restored??'—'} / {summary.inputs}</b></div>
      {actions}
      {!version.revision.reviewed_at&&<Organize key={version.revision.id} workspace={workspace} removed={data.removed_formulas}/>}
      {data.diagrams.length>1&&!version.revision.reviewed_at&&<>
        <button className="button secondary small" onClick={()=>setDialog('merge')}>合并通式</button>
      </>}
      <button className="button primary small" disabled={savingStereo||!variables.length} onClick={()=>setDialog('actual')}>
        <Download size={15}/>导出具体取代基</button>
      <button className="button secondary small ws-export-trigger" aria-description={active?column.group:"本批全部变量"} disabled={savingStereo||!variables.length} onClick={()=>setDialog('word')}>
        <Download size={15}/>{active?'导出 '+[references.get(column.group),column.label].filter(Boolean).join(' · ')+' 来源表':'导出取代基来源表'}</button>
    </div>
    {(issues.length>0||optional>0||mute||showOptions)&&<div className="ws-counts">
      {rows.some(r=>r.code==='drawing_blocked')&&<p role="alert" className="v2-warn">通式连接待检查，请先修正通式连接后再试算。受影响编号 {rows.filter(r=>r.code==='drawing_blocked').map(r=>r.id).join('、')}</p>}
      {(issues.length>0||counts.skipped>0||events.length>0)&&<div className="ws-buttons">
        {mode==='issues'&&<button className="text-button" onClick={()=>{
          setMode('matrix');setKeyword('');setValueFilter('');setFilter('')
        }}>返回全部化合物</button>}
        {!version.revision.reviewed_at&&(batchRows.length>1&&batchRows.includes(current)?
          <button className="button secondary small" onClick={()=>setAssignment({
            group:current.candidate_groups[0],scope:new Set(batchRows.map(r=>r.line))
          })}>批量处理待确认项</button>:
          version.assignment_decision_options?.some(o=>issueLines.has(o.line))&&
          <button className="button secondary small" onClick={()=>workspace.open('assignments')}>批量处理待确认项</button>)}
        {['',...Object.keys(statuses)].filter(k=>!k||k!=='excluded'&&counts[k]&&(mode!=='issues'||!['verified','skipped'].includes(k))).map(k=>
          <button key={k} className="ws-pill" data-state={k} aria-pressed={filter===k}
            onClick={()=>setFilter(k)}>{k?statuses[k]:mode==='issues'?'全部异常':'全部输入'} <b>{k?counts[k]:mode==='issues'?issues.length:rows.length}</b></button>)}
        {['excluded','undo'].map(k=>filteredEvents(k).length>0&&<button className="ws-pill" data-state={k} key={k}
          aria-pressed={filter===k} onClick={()=>setFilter(k)}>{k==='undo'?'已撤回':'已排除'} <b>{new Set(filteredEvents(k).map(e=>e.line)).size}</b></button>)}
        {events.length>0&&!version.revision.reviewed_at&&<button className="text-button" onClick={()=>{
          const lines=new Set(visible.map(r=>r.line))
          setRecovery(isEvent(filter)?filteredEvents(filter).filter(e=>lines.has(e.line)):events)
        }} disabled={isEvent(filter)&&!visible.length}>{isEvent(filter)?'批量恢复筛选记录':'管理排除与撤回'}</button>}
      </div>}
      {connections>0&&<small>外接键待核对 {connections} 条{stereoChecks>0&&' · 构型待核对 '+stereoChecks+' 条'}</small>}
      {(optional>0||mute)&&<div className="ws-stereo-bar"><label title={version.revision.reviewed_at?'已审核版本不可修改':'仅跳过未指定构型这一项提醒，保留原始结构和全部其他核验'}>
        <input type="checkbox" checked={mute} disabled={savingStereo||!!version.revision.reviewed_at}
          onChange={e=>setStereo(e.target.checked)}/> {mute?'已跳过构型提醒':'本批无需核对构型'} · {optional-overrides} 条{overrides>0?'（另有 '+overrides+' 条单独设置）':''}
        <small>{savingStereo?'正在保存…':version.revision.reviewed_at?'已审核，设置已锁定':'本批成员及 Word 同步'+(mute?'，取消勾选可恢复':'')}</small></label>
        <button className="text-button"
        disabled={savingStereo||!!version.revision.reviewed_at} onClick={()=>{setStereoError('');setDialog('stereo')}}>构型提醒范围</button></div>}
      {stereoError&&dialog!=='stereo'&&<span className="field-error" role="alert">{stereoError}</span>}
    </div>}
    <div className={'ws-layout'+(!issues.length&&!optional&&!mute&&!showOptions?' ws-clear':'')}>
      <section className="v2-panel ws-main">
        <div className="ws-filters">
          <label className="v2-search"><Search size={15}/><input type="search" placeholder="精确查编号" aria-label="核对编号"
            value={keyword} onChange={e=>setKeyword(e.target.value)} onBlur={e=>{
              if(keyword.trim()&&visible.length===1&&!e.relatedTarget&&current!==visible[0])choose(visible[0])
            }} onKeyDown={e=>{
              if(e.key==='Enter'&&visible.length===1)choose(visible[0])
            }}/></label>
          {variables.length===1&&<strong>{column.label}</strong>}
          {variables.length>1&&<select aria-label="核对变量" value={column?.key} onChange={e=>switchColumn(e.target.value)}>
            {variables.map(c=><option key={c.key} value={c.key}>{references.has(c.group)?references.get(c.group)+' · ':''}{c.label}{references.size>0&&' · '+c.group}</option>)}
          </select>}
          {column&&<select aria-label="筛选变量取值" value={valueFilter} onChange={e=>setValueFilter(e.target.value)}>
            <option value="">全部取值 ({column.values.length})</option>
            {column.values.map((v,i)=><option key={v.id} value={String(v.id)}>{i+1} · {valueName(v)||v.value} · 本批 {new Set(v.lines).size} 条</option>)}
          </select>}
          {mode!=='gallery'&&<select aria-label="结构图大小" value={scale} onChange={e=>setScale(e.target.value)}>
            <option value="normal">标准图</option><option value="large">大图</option><option value="small">小图</option></select>}
          {(filter||keyword||valueFilter)&&<button className="text-button" onClick={()=>{
            setValueFilter('');setFilter('');setKeyword('')
          }}>清空筛选</button>}
        </div>
        {visible.includes(current)&&<FragmentEvidence data={data} keys={column?[column.key]:null}
          line={mode==='gallery'?null:current.line} onChoose={s=>{setKeyword('');setFilter('');setValueFilter('');choose(rows.find(r=>r.line===s.line),column?.key)}}/>}
        {!visible.length?<div className="ws-empty">当前筛选没有匹配的编号。 <button className="text-button" onClick={()=>{
          setValueFilter('');setKeyword('');setFilter('');setMode('matrix')
        }}>查看全部输入</button></div>:mode==='gallery'?<Gallery {...{column,choose,byLine,current,locked}} active={item} rows={visible}/>:
          <Matrix columns={displayColumns} groups={version.revision.data.groups} references={references} rows={visible} {...{byLine,byId,current,choose,scale}} active={column?.key} issues={mode==='issues'}/>}
        <div className="ws-table-foot">
          {gallery?<span>{column.label} 共 {gallery.count} 种取值，来自 {gallery.sources.size} / {visible.length} 条{visible.length===rows.length?'输入':'筛选结果'}</span>:
            <span>显示 {visible.length} / {rows.length} 条输入</span>}
          <SavedFragments workspace={workspace} column={column} identifier={visible.includes(current)?current.id:null}
            onLocate={(source,key)=>{
              const row=rows.find(r=>r.line===source.line&&r.id===source.id)
              if(!row)return
              if(!visible.includes(row)){setFilter('');setValueFilter('');setKeyword('')}
              setMode('matrix')
              choose(row,key)
            }} variables={variables}/>
          <button className="text-button" onClick={()=>setDialog('stats')}>{data.diagrams.length>1?'查看各图统计':'还原明细'}</button>
          {mode!=='gallery'&&references.size>1&&<button className="ws-pill" aria-pressed={focusOnly}
            onClick={()=>setFocusOnly(!focusOnly)}>{focusOnly?'显示全部通式':'只看当前式的变量'}</button>}
          {mode!=='gallery'&&references.size>1&&<span>灰色横线表示属于其他通式</span>}</div>
      </section>
      {visible.includes(current)?<Inspector key={current.line} {...{workspace,current,column,cell,item,edit,highlight,setHighlight,choose}}
        columns={variables} events={events.filter(e=>e.line===current.line)} openRecovery={setRecovery} row={byLine.get(current.line)} onShowIssue={mode==='gallery'?()=>switchMode('issues'):null}
        onAssign={group=>setAssignment({group})} onCut={()=>setDialog('cut')}
        peers={peers.length<=8?peers:[]} nextIssue={nextIssue} onRename={()=>setDialog('rename')}/>:
        <aside className="ws-inspector v2-panel">
          <h2>取代基与来源</h2>
          {visible.length?<><p>已选编号不在当前筛选结果中。点击左侧编号或片段继续核对。</p>
            <button className="button secondary" onClick={()=>choose(visible[0])}>核对第一条结果</button></>:
            <p>当前筛选没有输入需要核对。</p>}
        </aside>}
    </div>
    {dialog==='stereo'&&<StereoOptions {...{rows,preference}} busy={savingStereo} error={stereoError} submit={setStereo}
      onClose={()=>{setDialog('');setStereoError('')}}/>}
    {recovery&&<Recovery workspace={workspace} events={recovery} onClose={()=>setRecovery(null)}/>}
    {assignment&&<AssignmentDialog workspace={editing} row={current} {...assignment} onClose={()=>setAssignment(null)}/>}
    {dialog==='stats'&&<Modal title={data.diagrams.length>1?'各图统计':'还原明细'} onClose={()=>setDialog('')}>
      <div className="ws-export">
          {!optional&&!mute&&!version.revision.reviewed_at&&<button className="text-button" onClick={()=>setDialog('stereo')}>构型提醒范围</button>}
          <div><p>共 {data.diagrams.filter(d=>!d.fixed).length} 张通式、{data.diagrams.filter(d=>d.fixed).length} 个固定结构，
            有效去重结构 {batch.unique} 个。
            按输入行统计，{summary.confirmed} 条还原且无待核事项，{summary.pending} 条待核对。</p>
            {data.diagrams.map(d=><p key={d.name}>{references.has(d.name)&&references.get(d.name)+' · '}{d.name} · 已分配 {d.assigned} · 还原且无待核事项 {d.confirmed}</p>)}
          </div>
      </div>
    </Modal>}
    {dialog==='merge'&&<MergeDialog workspace={workspace} onClose={()=>setDialog('')}/>}
    {dialog==='cut'&&<CutDialog workspace={editing} row={current} column={column} onClose={()=>setDialog('')}/>}
    {['actual','word'].includes(dialog)&&<VariableExport skipped={counts.skipped} actual={dialog==='actual'} references={references} {...{data,path}} initial={active} current={column} onClose={()=>setDialog('')}/>}
    {dialog==='rename'&&<RenameVariable workspace={editing} {...{column,path}} onClose={()=>setDialog('')}/>}
    {confirmation}
  </>
}

export default function VariableReview({workspace,openEditor,actions}) {
  const path=workspace.root+'/revisions/'+workspace.state.version.revision.id+'/workspace/variables'
  const [data,setData]=useState(null)
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    const controller=new AbortController()
    const {signal}=controller
    api(path,{signal}).then(result=>{if(!signal.aborted)setData(result)})
      .catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,retry])
  if(error)return <div role="alert" className="alert error">{error} <button className="text-button"
    onClick={()=>{setError('');setRetry(k=>k+1);workspace.refresh()}}>重新读取取代基</button></div>
  if(!data)return <Busy>正在整理取代基和来源…</Busy>
  return <ReviewBody {...{workspace,openEditor,data,setData,path,actions}}/>
}

// Preserve the existing cascade before SourceInspector loads the trace styles.
import FragmentEvidence from './FragmentEvidence'
import { reviewKeys, restoreFilters, isEvent, visibleRows, reviewFocus } from './reviewFilters'
import Inspector from './SourceInspector'
import {unassignedLabel} from './reviewReason'
import Gallery from './FragmentGallery'
import Matrix from './AssignmentMatrix'
import {valueName} from './VariableValue'
import {needsAttention,ports,isLinked,cellValue,checkConnection} from './reviewRows'
import {checkSummary,reviewLabels as statuses} from '../../../app/workspaceStatus'
import React, {useEffect,useMemo,useState} from 'react'
import {Download,Search} from 'lucide-react'
import {api} from '../../../services/api'
import {Busy,Modal} from '../../../components/WorkbenchUi'
import {useStage1Save} from '../../revisions/RevisionSave'
import {fragmentEdits} from '../../structure-editor/fragmentEdits'
import MergeDialog from '../../formulas/design/MergeDialog'
import AssignmentDialog from './AssignmentDialog'
import CutDialog from './CutDialog'
import {SavedFragments} from './SavedFragments'
import VariableExport from './VariableExport'
import Organize from './Organize'
import { recoveryScope } from './recoverySelection'
import {Recovery,StereoOptions} from './ReviewOptions'
import RenameVariable from './RenameVariable'

const modes=[['matrix','按化合物'],['gallery','取代基汇总与去重'],['issues','异常与待核对']]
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

function ReviewBody({workspace,data,setData,path,openEditor,actions}) {
  const {root,state:{batch,version},cursor,navigate,refresh}=workspace
  const {confirmation,saveChange}=useStage1Save(root)
  const {prefs, trace} = reviewKeys(workspace.actor, root, batch.id)
  const byLine=useMemo(()=>new Map(batch.records.map(r=>[r.line,r])),[batch])
  const {rows,variables,counts,stereo_preference:preference}=data
  const mute=preference.skip
  const locked=useMemo(()=>new Set(rows.filter(r=>r.locked).map(r=>r.line)),[rows])
  const events=useMemo(()=>data.exceptions||[],[data.exceptions])
  const [recovery, setRecovery] = useState(/** @type {ReturnType<typeof recoveryScope> | null} */ (null))
  const showOptions=!!events.length
  const filteredEvents=kind=>events.filter(e=>e.disposition===kind)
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
  const [initial] = useState(() => restoreFilters({prefs, trace, data, line:cursor.line, revision:version.revision.id}))
  const { prior } = initial
  const [mode,setMode]=useState(initial.mode)
  const [keyword,setKeyword]=useState(prior.keyword||'')
  const [valueFilter,setValueFilter]=useState(initial.valueFilter)
  const [choice,setChoice]=useState(initial.choice)
  const [highlight,setHighlight]=useState()
  const [filterOpen,setFilterOpen]=useState(false)
  const [scale,setScale]=useState(prior.scale||'normal')
  const [assignment,setAssignment]=useState(null)
  const exportChoices=React.useRef(new Map())
  const [dialog,setDialog]=useState('')
  const byId=useMemo(()=>new Map(variables.flatMap(c=>c.values.map(v=>[v.id,v]))),[variables])
  const origin=choice?.from===version.revision.id&&choice?.line===cursor.line&&
    ['document','scope','design'].includes(choice.step)?choice.step:null
  const editing=origin&&origin!=='design'?{...workspace,refresh:step=>refresh(step==='check'?origin:step)}:workspace
  const issues=rows.filter(needsAttention)
  const issueLines=new Set(issues.map(r=>r.line))
  const connections=issues.filter(checkConnection).length
  const stereoChecks=issues.filter(r=>r.stereo_only).length
  const drawing=version.job.result?.drawing_summary
  const priority=useMemo(()=>reviewFocus(rows,drawing,events),[rows,drawing,events])
  // A saved position or an explicit source link takes precedence over triage.
  const requested=workspace.reviewTarget?.current
  const firstVisit=!prior.digest&&!origin&&!version.revision.reviewed_at&&
    !(requested?.revision===version.revision.id&&requested.line===cursor.line)
  const [filter,setFilter]=useState(firstVisit&&priority.enabled?'priority':initial.filter)
  const focused=filter==='priority'
  const [initialIssue,setInitialIssue]=useState(()=>{
    if(!firstVisit)return null
    return issues.find(r=>r.status==='unassigned')||issues.find(r=>r.status==='unverified')||issues[0]||
      (focused&&rows.find(r=>priority.lines.has(r.line)))||null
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
      try{sessionStorage.removeItem(trace)}catch{}
    }
  },[origin])
  const visible=useMemo(()=>visibleRows({rows,mode,keyword,filter,column,valueFilter,events,priority}),
    [rows,mode,keyword,filter,column,valueFilter,events,priority])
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
    if(focused||(next==='issues'&&['verified','skipped'].includes(filter)))setFilter('')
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
  const skippedByGroup = new Map()
  for (const row of rows) {
    if (row.status !== 'skipped') continue
    for (const name of new Set(row.groups)) {
      skippedByGroup.set(name, (skippedByGroup.get(name) || 0) + 1)
    }
  }
  return <>
    <div className="ws-checkbar" data-version={version.revision.id}>
      {origin&&<button className="button secondary small" onClick={()=>navigate({step:origin})}>
        {origin==='design'?'返回通式原位置':origin==='scope'?'返回范围概括原位置':'返回正文原位置'}</button>}
      <div className="v2-modebar">{modes.filter(([key])=>key!=='issues'||issues.length||mode==='issues').map(([key,label])=><button key={key} aria-pressed={mode===key}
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
    {(issues.length>0||optional>0||mute||showOptions||priority.enabled)&&<div className="ws-counts">
      {rows.some(r=>r.code==='drawing_blocked')&&<p role="alert" className="v2-warn">通式连接待检查，请先修正通式连接后再试算。受影响编号 {rows.filter(r=>r.code==='drawing_blocked').map(r=>r.id).join('、')}</p>}
      {(issues.length>0||counts.skipped>0||events.length>0||priority.enabled)&&<div className="ws-buttons">
        {mode==='issues'&&<button className="text-button" onClick={()=>{
          setMode('matrix');setKeyword('');setValueFilter('');setFilter('')
        }}>返回全部化合物</button>}
        {!version.revision.reviewed_at&&(batchRows.length>1&&batchRows.includes(current)?
          <button className="button secondary small" onClick={()=>setAssignment({
            group:current.candidate_groups[0],scope:new Set(batchRows.map(r=>r.line))
          })}>批量处理待确认项</button>:
          version.assignment_decision_options?.some(o=>issueLines.has(o.line))&&
          <button className="button secondary small" onClick={()=>workspace.open('assignments')}>批量处理待确认项</button>)}
        {priority.enabled&&mode==='matrix'&&(priority.lines.size?
          <button className="ws-pill" aria-pressed={focused} title="待核对、归属或切口变化、排除与撤回记录，按原行合并"
            onClick={()=>{setKeyword('');setValueFilter('');setFilter('priority')}}>优先核对 <b>{priority.lines.size}</b></button>:
          focused&&<small>优先显示 {priority.lines.size} 条待核对</small>)}
        {['',...Object.keys(statuses)].filter(k=>!k||k!=='excluded'&&counts[k]&&(mode!=='issues'||!['verified','skipped'].includes(k))).map(k=>
          <button key={k} className="ws-pill" data-state={k} aria-pressed={filter===k}
            onClick={()=>setFilter(k)}>{k==='unassigned'?unassignedLabel(rows):k?statuses[k]:mode==='issues'?'全部异常':'全部输入'} <b>{k?counts[k]:mode==='issues'?issues.length:rows.length}</b></button>)}
        {['excluded','undo'].map(k=>filteredEvents(k).length>0&&<button className="ws-pill" data-state={k} key={k}
          aria-pressed={filter===k} onClick={()=>setFilter(k)}>{k==='undo'?'已撤回':'已排除'} <b>{new Set(filteredEvents(k).map(e=>e.line)).size}</b></button>)}
        {events.length>0&&!version.revision.reviewed_at&&<button className="text-button" onClick={()=>{
          const lines=new Set(visible.map(r=>r.line))
                    setRecovery(recoveryScope(events, isEvent(filter) ? filter : null, lines))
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
    <div className={'ws-layout'+(!issues.length&&!optional&&!mute&&!showOptions&&!priority.enabled?' ws-clear':'')}>
      <section className="v2-panel ws-main">
        <div className="ws-filters">
          {(rows.length>1||keyword)&&<label className="v2-search"><Search size={15}/><input type="search" placeholder="精确查编号" aria-label="核对编号"
            value={keyword} onChange={e=>{if(focused)setFilter('');setKeyword(e.target.value)}} onBlur={e=>{
              if(keyword.trim()&&visible.length===1&&!e.relatedTarget&&current!==visible[0])choose(visible[0])
            }} onKeyDown={e=>{
              if(e.key==='Enter'&&visible.length===1)choose(visible[0])
            }}/></label>}
          {mode!=='gallery'&&<button type="button" className="ws-pill" aria-expanded={filterOpen}
            onClick={()=>setFilterOpen(!filterOpen)}>{filterOpen?'收起筛选':'筛选与显示'}{!filterOpen&&column&&valueFilter?' · '+column.label+' 已筛选':''}</button>}
          {variables.length===1&&<strong>{column.label}</strong>}
          <div style={{display:filterOpen||mode==='gallery'?'contents':'none'}}>
          {variables.length>1&&<select aria-label="核对变量" value={column?.key} onChange={e=>switchColumn(e.target.value)}>
            {variables.map(c=><option key={c.key} value={c.key}>{references.has(c.group)?references.get(c.group)+' · ':''}{c.label}{references.size>0&&' · '+c.group}</option>)}
          </select>}
          {column&&(valueFilter||column.values.length>1||(column.values.length===1&&new Set(column.values[0].lines).size<rows.length))&&<select aria-label="筛选变量取值"  value={valueFilter} onChange={e=>{if(focused)setFilter('');setValueFilter(e.target.value)}}>
            <option value="">全部取值 ({column.values.length})</option>
            {column.values.map((v,i)=><option key={v.id} value={String(v.id)}>{i+1} · {valueName(v)||'例如 '+(byLine.get(v.lines[0])?.id||'第 '+v.lines[0]+' 行')} · 本批 {new Set(v.lines).size} 条</option>)}
          </select>}
          {mode!=='gallery'&&<select aria-label="结构图大小" value={scale} onChange={e=>setScale(e.target.value)}>
            <option value="normal">标准图</option><option value="large">大图</option><option value="small">小图</option></select>}
          </div>
          {(filter||keyword||valueFilter)&&<button className="text-button" onClick={()=>{
            setValueFilter('');setFilter('');setKeyword('')
          }}>清空筛选</button>}
        </div>
        {visible.includes(current)&&<FragmentEvidence data={data} keys={column?[column.key]:null}
          line={mode==='gallery'?null:current.line} onChoose={s=>{setKeyword('');setFilter('');setValueFilter('');choose(rows.find(r=>r.line===s.line),column?.key)}}/>}
        {!visible.length?<div className="ws-empty">当前筛选没有匹配的编号。 <button className="text-button" onClick={()=>{
          setValueFilter('');setKeyword('');setFilter('');setMode('matrix')
        }}>查看全部输入</button></div>:mode==='gallery'?<Gallery {...{column,choose,byLine,current,locked}} active={item} rows={visible}/>:
          <Matrix columns={displayColumns} groups={version.revision.data.groups} references={references} rows={visible} {...{byLine,byId,current,choose,scale}}
            active={column?.key} issues={mode==='issues'||focused} changes={focused?priority.changes:null}/>}
        <div className="ws-table-foot">
          {gallery?<span>{column.label} 共 {gallery.count} 种取值，来自 {gallery.sources.size} / {visible.length} 条{visible.length===rows.length?'输入':'筛选结果'}</span>:
            <span>显示 {visible.length} / {rows.length} 条输入</span>}
          <SavedFragments fragmentSets={data.fragment_sets} workspace={workspace} column={column} identifier={visible.includes(current)?current.id:null}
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
      {visible.includes(current)?<Inspector fragmentSets={data.fragment_sets} key={current.line} {...{workspace,current,column,cell,item,edit,highlight,setHighlight,choose}}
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
            按输入行统计，已跳过构型单列，仍保留原始提醒。</p>
            <p>整批 · 还原且无待核事项 {summary.confirmed} · 已跳过构型 {counts.skipped} · 待核对 {summary.pending}</p>
            {data.diagrams.map(d=>{
              const skipped = skippedByGroup.get(d.name) || 0
              return <p key={d.name}>{references.has(d.name)&&references.get(d.name)+' · '}{d.name} · 已分配 {d.assigned} · 还原且无待核事项 {d.confirmed-skipped} · 已跳过构型 {skipped} · 待核对 {d.assigned-d.confirmed}</p>
            })}
          </div>
      </div>
    </Modal>}
    {dialog==='merge'&&<MergeDialog workspace={workspace} onClose={()=>setDialog('')}/>}
    {dialog==='cut'&&<CutDialog fragmentSets={data.fragment_sets} workspace={editing} row={current} column={column} onClose={()=>setDialog('')}/>}
    {['actual','word'].includes(dialog)&&<VariableExport choices={exportChoices.current} skipped={counts.skipped} actual={dialog==='actual'} references={references} {...{data,path}} initial={active} current={column} onClose={()=>setDialog('')}/>}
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

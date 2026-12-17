import React,{useEffect,useMemo,useRef,useState} from 'react'
import {ArrowRight,Download,LockKeyhole,Search,Scissors,PenLine,Layers} from 'lucide-react'
import {api,issueName} from '../api'
import {Busy,Mol} from '../common'
import InputAssignmentTrace from '../InputAssignmentTrace'
import {applyConfirmedChange,useStage1Save} from '../Stage1Save'
import {simpleFragmentName} from '../FormulaSubstituents'
import MergeDialog from './MergeDialog'
import AssignmentDialog from './AssignmentDialog'
import CutDialog from './CutDialog'
import VariableExport from './VariableExport'
import RenameVariable from './RenameVariable'

const statuses={verified:'还原一致',ambiguous:'多种归属待确认',unconfirmed:'切口待确认',review:'还原后待核对',
  unassigned:'未匹配',unverified:'还原异常',incomplete:'未核完',excluded:'已排除或撤回',invalid:'输入异常'}
const modes=[['matrix','按化合物'],['gallery','按变量'],['issues','只看异常']]
const valueName=item=>item.text||simpleFragmentName(item.value)
const ports=item=>[...item.value.matchAll(/\[\*:(\d+)\]/g)].map(m=>Number(m[1]))
const isLinked=item=>/^R\d+=/.test(item.term)

function Value({item}) {
  const label=valueName(item)
  return <div className="ws-value">
    {!item.text&&<Mol compact smiles={item.value} substituent monochrome alt="完整取代基"/>}
    {label&&<small>{label}</small>}
    {item.sites.length>1&&<small>联合连接</small>}
  </div>
}

function editFragment({item,column,root,revision,openEditor,saveChange,refresh,nested}) {
  const path=root+'/revisions/'+revision
  const linked=isLinked(item)
  const group=column.group
  const original=item.value
  const target={group,original}
  const sites=item.order?.length?item.order:ports(item)
  const splitBody=(template,display_mode)=>({...target,template,display_mode,format:'molfile'})
  const splitConfig=!linked&&sites.length===1?{
    site:sites[0],nested:false,treePath:path+'/fragment-split/tree',treeBody:target,
    applyTree:async previewId=>{await applyConfirmedChange(root,revision,previewId);await refresh('check')},
    onPreviewSplit:(template,mode)=>api(path+'/fragment-split/preview',{method:'POST',body:splitBody(template,mode)}),
    onApplySplit:async(template,mode,check)=>{
      await saveChange(revision,path+'/fragment-split',splitBody(template,mode),check)
      await refresh('check')
    },
  }:null
  openEditor(original,async(replacement,check)=>{
    const request={...target,replacement,format:'molfile'}
    if(linked) request.linked_site=Number(column.slot.slice(1))
    await saveChange(revision,path+'/fragment?confirm_impact=true',request,check)
    await refresh('check')
  },{
    title:(nested?'设置下一级取代基':'编辑取代基')+' · '+column.label,
    direct:true,fragmentSites:sites,fragmentConnectionNote:item.direction,splitConfig,initialMode:nested?'split':'replace',
    cdxmlUrl:'/api/structure/cdxml?'+new URLSearchParams({smiles:original,substituent:'true'}),
    submitLabel:'检查修改影响',
    hint:'请保留全部连接端及键型。当前通式中引用该取值的编号为 '+item.ids.join('、')+'。修改后需核对原分子是否仍可还原。',
  })
}

function Matrix({columns,rows,byLine,byId,current,active,choose,scale,issues}) {
  const scroll=useRef(null)
  useEffect(()=>{
    const panel=scroll.current
    const target=panel.querySelector('tr[aria-selected=true]')
    if(!target)return
    const top=target.offsetTop-panel.querySelector('thead').offsetHeight
    if(top<panel.scrollTop||target.offsetTop+target.offsetHeight>panel.scrollTop+panel.clientHeight)
      panel.scrollTop=top
  },[current.line,rows,scale])
  return <div className={'ws-table '+scale} ref={scroll}>
    <table aria-label="取代基结构矩阵">
      <thead><tr><th>编号</th><th>原始结构</th><th>状态</th>
        {columns.map(c=><th key={c.key}><strong>{c.label}</strong><small>{c.group}</small></th>)}</tr></thead>
      <tbody>{rows.map(row=>{
        const source=byLine.get(row.line)
        const select=()=>choose(row)
        return <tr key={row.line} aria-selected={current.line===row.line}>
          <td><button onClick={select} title={'原表第 '+row.line+' 行'}>{row.id||'行 '+row.line}{row.locked&&<LockKeyhole size={13}/>}</button></td>
          <td><button aria-label={'核对原图 '+row.line} onClick={select}><Mol compact smiles={source.key?source.raw||source.key:null} alt="原始结构"/></button></td>
          <td><button onClick={select} className={row.status!=='verified'?'v2-warn':''}>{statuses[row.status]}
            {issues&&<small>{row.reasons[0]||issueName[source.problems[0]]||issueName[source.warnings?.[0]]}</small>}</button></td>
          {columns.map(c=><td key={c.key}>{row.cells[c.key]?.map((cell,i)=>
            <button key={i} aria-label={'核对 '+row.id+' '+c.label+' '+c.group} aria-pressed={current===row&&active===c.key}
              onClick={()=>choose(row,c.key,cell)}><Value item={byId.get(cell.id)}/></button>)||
              <small>{row.missing.includes(c.key)?'未识别 · 待核对':row.status==='invalid'?'输入异常':
                row.candidate_groups.includes(c.group)?statuses[row.status]:
                Object.keys(row.cells).some(k=>k.split('/')[0]===c.key.split('/')[0])?'未识别':'—'}</small>}</td>)}
        </tr>
      })}</tbody>
    </table>
    {!rows.length&&<div className="ws-empty">没有符合筛选条件的输入。</div>}
  </div>
}

function Gallery({column,active,choose,rows,byLine}) {
  const included=new Map(rows.map(r=>[r.line,r]))
  const items=column?.values.filter(v=>v.lines.some(line=>included.has(line)))||[]
  return <div className="ws-gallery">
    {items.map(item=>{
      const matched=item.lines.filter(line=>included.has(line))
      return <section key={item.id} className={item.id===active?.id?'selected':''}>
        <button className="ws-tile" onClick={()=>choose(included.get(matched[0]),column.key)}>
          <Value item={item}/><strong>出现 {item.lines.length} 次 · {new Set(item.lines).size} 条输入</strong>
          {!!item.pending.length&&<small className="v2-warn">{item.pending.length} 条待核对</small>}
        </button>
        <div className="ws-buttons">{matched.map(line=><button key={line} className="ws-pill"
          onClick={()=>choose(included.get(line),column.key)}>{byLine.get(line).id}</button>)}</div>
      </section>
    })}
    {!items.length&&<div className="ws-empty">该变量没有符合条件的取值。</div>}
  </div>
}

function Inspector({workspace,current,row,column,cell,item,onCut,onAssign,onRename,edit,highlight,setHighlight,choose,columns,nextIssue}) {
  const {root,state:{version},navigate,refresh}=workspace
  const revision=version.revision.id
  const path=root+'/revisions/'+revision
  const [busy,setBusy]=useState(false)
  const [zoom,setZoom]=useState(1)
  const [marked,setMarked]=useState(false)
  const [failure,setFailure]=useState('')
  const activeDecision=version.assignment_decision_options?.find(o=>o.line===row.line)
  const canLock=activeDecision?.action==='lock'||(activeDecision?.action==='clear'&&current.locked)
  const groups=version.revision.data.groups
  const sourceGroup=groups.find(g=>g.name===column?.group)
  const reviewIssue=current.status!=='verified'
  const readOnly=!!version.revision.reviewed_at
  const editable=item?.kind==='fragment'&&item.order.length>0&&!readOnly&&!current.locked&&!busy
  const canCut=editable&&current.status==='verified'&&(isLinked(item)||ports(item).length===1)
  const onDecide=async (action,lines)=>{
    setBusy(true)
    try {
      await api(path+'/assignment-decisions',{method:'POST',body:{action,lines}})
      await refresh('check')
    } finally {setBusy(false)}
  }
  const atoms=highlight!==undefined?highlight:(marked?cell?.attachments:cell?.atoms?.length?cell.atoms:cell?.attachments)
  useEffect(()=>setMarked(false),[cell])
  return <aside className="ws-inspector v2-panel">
    <div className="v2-row"><h2>取代基与来源</h2><strong>{row.id||'行 '+row.line}</strong>
      {canLock&&!readOnly&&<button className="ws-pill" disabled={busy}
        onClick={()=>{setFailure('');onDecide(activeDecision.action,[current.line]).catch(e=>setFailure(e.message))}}>
        {current.locked?'解除锁定':'锁定当前拆分结果'}</button>}
    </div>
    {failure&&<p role="alert" className="field-error">{failure}</p>}
    <div className="ws-source">
      <div className="v2-zoom" style={{width:zoom*100+'%',height:zoom*100+'%'}}>
        <Mol smiles={row.problems.length?row.key:row.raw||row.key} atoms={atoms} alt={'原始分子 '+row.id}/>
      </div>
      <button aria-label={zoom===1?'放大原图':'还原原图'} onClick={()=>setZoom(zoom===1?1.65:1)}>{zoom===1?'放大':'还原'}</button>
    </div>
    <div className="ws-buttons">
      {columns.filter(c=>current.cells[c.key]).map(c=><button className="ws-pill" key={c.key} aria-pressed={column===c}
        onClick={()=>choose(current,c.key)}>{c.label}</button>)}
      {!!cell?.attachments?.length&&<button className="text-button" onClick={()=>{setHighlight(undefined);setMarked(!marked)}}>
        {marked?'显示片段':'定位连接端'}</button>}
    </div>
    {item&&<div className="ws-current"><Value item={item}/><div><b>{column.label}</b>
      <small>{column.group}</small><small>{new Set(item.lines).size} 条输入使用此值</small>
      {column.slot.startsWith('R')&&!readOnly&&<button className="text-button" disabled={busy}
        onClick={onRename}>修改变量名称</button>}
      {cell?.alignment==='ambiguous'&&<small className="v2-warn">映射不唯一，请展开明细确认。</small>}</div></div>}
    {item?.direction&&<small>{item.direction}</small>}
    {current.reasons.map(t=><p className="v2-warn" key={t}>{t}</p>)}
    {[...row.problems,...(row.warnings||[])].map(t=><p className="v2-warn" key={t}>{issueName[t]||t}</p>)}
    {current.unplaced.map((t,i)=><p className="v2-warn" key={i}>{t.group} · 未定位片段 {t.term}</p>)}
    {!readOnly&&!current.locked&&['ambiguous','unconfirmed'].includes(current.status)&&current.candidate_groups.map(group=>
      <button className="button primary" key={group} onClick={()=>onAssign(group)}>比较取代基归属
        {current.candidates?' · '+current.candidates+' 种':''}{current.candidate_groups.length>1?' · '+group:''}</button>)}
    {current.locked&&<strong>当前分子的切口与取值已锁定</strong>}
    {canCut&&<button className="button primary" onClick={onCut}><Scissors size={15}/>
      {isLinked(item)?'重新调整切口':'点键拆分为相连变量'}</button>}
    {editable&&<div className="ws-buttons">
      <button className="button secondary small" onClick={()=>edit(false)}><PenLine size={14}/>编辑取代基</button>
      {!isLinked(item)&&ports(item).length===1&&<button className="button secondary small" onClick={()=>edit(true)}>
        <Layers size={14}/>设置下一级取代基</button>}
    </div>}
    {reviewIssue&&<>
      {current.status!=='invalid'&&sourceGroup&&<details open>
        <summary>{current.status==='unassigned'?'对照通式':'当前通式'} · {sourceGroup.name}</summary>
        <Mol compact smiles={sourceGroup.core} xSites={sourceGroup.x_sites||Number(!!sourceGroup.x1)}/>
      </details>}
      <p>{{invalid:'先核对源文件中的编号与结构，修正后在新项目中导入。',
        unassigned:'对照母核与原图，检查外接位置和可变原子。可在原图上修改后整批试算。',
        unverified:'检查变量归属和连接端。建议先比较切口，再核对变动编号。',
        review:'先确认立体标记和各处连接位置，必要时在原图中调整。'}[current.status]}</p>
      <div className="ws-buttons">
        {current.status!=='invalid'&&<button className="button secondary small"
          onClick={()=>navigate({step:'design',mode:'provided'})}>返回通式设计并重新匹配</button>}
        {nextIssue&&<button className="button secondary small" onClick={()=>choose(nextIssue)}>下一条异常</button>}
      </div>
    </>}
    <InputAssignmentTrace line={row.line} path={path+'/input-traces/'+row.line} busy={busy}
      onHighlight={setHighlight} activeAtoms={highlight} onDecide={!readOnly&&!canLock?onDecide:undefined} locate/>
  </aside>
}

function ReviewBody({workspace,data,path,openEditor}) {
  const {root,state:{batch,version},cursor,navigate,refresh}=workspace
  const {rows,variables}=data
  const {confirmation,saveChange}=useStage1Save(root)
  const prefs=JSON.stringify(['review',workspace.actor,root,batch.id])
  const [prior]=useState(()=>{
    try{return JSON.parse(sessionStorage.getItem(prefs))||{}}catch{return {}}
  })
  const same=prior.digest===data.digest
  const [mode,setMode]=useState(prior.mode||'matrix')
  const [keyword,setKeyword]=useState(prior.keyword||'')
  const [filter,setFilter]=useState(data.counts[prior.filter]?prior.filter:'')
  const [valueFilter,setValueFilter]=useState(same?prior.valueFilter||'':'')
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
  const [assignmentGroup,setAssignmentGroup]=useState('')
  const [dialog,setDialog]=useState('')
  const byLine=useMemo(()=>new Map(batch.records.map(r=>[r.line,r])),[batch])
  const byId=useMemo(()=>new Map(variables.flatMap(c=>c.values.map(v=>[v.id,v]))),[variables])
  const origin=choice?.from===version.revision.id&&choice?.line===cursor.line&&
    ['document','scope'].includes(choice.step)?choice.step:null
  const editing=origin?{...workspace,refresh:step=>refresh(step==='check'?origin:step)}:workspace
  const issues=rows.filter(r=>r.status!=='verified')
  const current=rows.find(r=>r.line===cursor.line)||rows.find(r=>Object.keys(r.cells).length)||rows[0]
  const column=variables.find(c=>c.key===choice?.key)||variables.find(c=>current.cells[c.key])||
    variables.find(c=>current.candidate_groups.includes(c.group))||variables[0]
  const cells=current.cells[column?.key]||[]
  const cell=cells.find(c=>c.id===choice?.id)||cells[0]
  const item=byId.get(cell?.id)
  useEffect(()=>{
    try{sessionStorage.setItem(prefs,JSON.stringify({digest:data.digest,mode,keyword,filter,valueFilter,scale,
      line:current.line,group:column?.group,slot:column?.slot,value:cell?.id}))}catch{}
  },[prefs,data.digest,mode,keyword,filter,valueFilter,scale,current.line,column,cell])
  useEffect(()=>{
    if(origin||choice?.step==='design'){
      setMode('matrix');setFilter('');setKeyword('');setValueFilter('')
      try{sessionStorage.removeItem(JSON.stringify(['writing',workspace.actor,root,batch.id])+'.trace')}catch{}
    }
  },[origin,choice?.step])
  const visible=useMemo(()=>rows.filter(r=>(
    (mode!=='issues'||r.status!=='verified')&&(!filter||r.status===filter)&&
    (!keyword.trim()||r.id===keyword.trim())&&(!valueFilter||r.cells[column?.key]?.some(c=>String(c.id)===valueFilter))
  )),[rows,mode,keyword,filter,column,valueFilter])
  function choose(row,key,selected) {
    const next=key||(row.cells[column?.key]?column.key:Object.keys(row.cells)[0])||variables.find(c=>row.candidate_groups.includes(c.group))?.key
    if(next!==column?.key)setValueFilter('')
    setChoice({...(origin&&row.line===choice.line?choice:{}),key:next||column?.key,id:selected?.id})
    setHighlight(undefined)
    if(cursor.line!==row.line)navigate({line:row.line})
  }
  function switchMode(next) {
    setMode(next)
    if(next==='issues'&&filter==='verified')setFilter('')
  }
  function switchColumn(key) {
    const row=current.cells[key]?current:rows.find(r=>r.cells[key])||current
    choose(row,key)
  }
  const edit=nested=>editFragment({item,column,root,revision:version.revision.id,openEditor,saveChange,refresh:editing.refresh,nested})
  const active=mode==='gallery'?column?.key:null
  const pending=visible.filter(r=>r.status!=='verified')
  const nextIssue=pending.length>1?pending[(pending.indexOf(current)+1)%pending.length]:null
  useEffect(()=>{
    if((mode==='issues'||filter&&filter!=='verified')&&!origin&&current.status==='verified'&&pending.length){
      choose(pending.find(row=>row.line>current.line)||pending[0])
    }
  },[mode,current.line,current.status,origin,visible])
  return <>
    <div className="ws-checkbar">
      {origin&&<button className="button secondary small" onClick={()=>navigate({step:origin})}>
        {origin==='scope'?'返回分层原位置':'返回正文原位置'}</button>}
      <div className="v2-modebar">{modes.map(([key,label])=><button key={key} aria-pressed={mode===key}
        onClick={()=>switchMode(key)}>{label}{key==='issues'?' '+issues.length:''}</button>)}</div>
      <div className="v2-stats">整稿还原 <b>{version.job.result.verified_ids.length} / {rows.length}</b></div>
      {data.diagrams.length>1&&!version.revision.reviewed_at&&<button className="button secondary small"
        onClick={()=>setDialog('merge')}>比较相似骨架</button>}
      <button className="button secondary small" disabled={!variables.length} onClick={()=>setDialog('word')}>
        <Download size={15}/>导出取代基</button>
      <button className="button primary small" onClick={()=>navigate({step:'document'})}>正文与导出<ArrowRight size={14}/></button>
    </div>
    <div className="ws-counts">
      <div className="ws-buttons">
        {['',...Object.keys(statuses)].filter(k=>!k||data.counts[k]).map(k=>
          <button key={k} className="ws-pill" data-state={k} aria-pressed={filter===k&&!keyword&&!valueFilter}
            onClick={()=>{
              setKeyword('');setValueFilter('');setMode('matrix');setFilter(k)
              choose(k?rows.find(r=>r.status===k):rows[0])
            }}>{k?statuses[k]:'全部输入'} <b>{k?data.counts[k]:rows.length}</b></button>)}
        <details><summary>查看各图统计</summary>
          <div><p>共 {data.diagrams.filter(d=>!d.fixed).length} 张通式、{data.diagrams.filter(d=>d.fixed).length} 个固定结构，
            有效去重结构 {new Set(batch.records.filter(r=>r.key&&!r.problems.length).map(r=>r.key)).size} 个。</p>
            {data.diagrams.map(d=><p key={d.name}>{d.name} · 已分配 {d.assigned} · 还原且无待核事项 {d.confirmed}</p>)}
          </div>
        </details>
      </div>
      <small>各状态互不重复。整稿还原含还原后待核对的编号，尚未选择的归属单独统计。</small>
    </div>
    <div className="ws-layout">
      <section className="v2-panel ws-main">
        <div className="ws-filters">
          <label className="v2-search"><Search size={15}/><input type="search" placeholder="精确查编号" aria-label="核对编号"
            value={keyword} onChange={e=>setKeyword(e.target.value)} onKeyDown={e=>{
              if(e.key==='Enter'&&visible.length===1)choose(visible[0])
            }}/></label>
          <select aria-label="匹配状态" value={filter} onChange={e=>setFilter(e.target.value)}>
            <option value="">全部状态</option>
            {Object.entries(statuses).filter(([k])=>mode!=='issues'||k!=='verified').map(([k,v])=>
              <option key={k} value={k}>{v}</option>)}
          </select>
          {!!variables.length&&<select aria-label="核对变量" value={column?.key} onChange={e=>switchColumn(e.target.value)}>
            {variables.map(c=><option key={c.key} value={c.key}>{c.label} · {c.group}</option>)}
          </select>}
          {column&&<select aria-label="筛选变量取值" value={valueFilter} onChange={e=>setValueFilter(e.target.value)}>
            <option value="">全部取值 ({column.values.length})</option>
            {column.values.map((v,i)=><option key={v.id} value={String(v.id)}>{i+1} · {valueName(v)||v.value} · {v.ids.length} 条</option>)}
          </select>}
          {mode!=='gallery'&&<select aria-label="结构图大小" value={scale} onChange={e=>setScale(e.target.value)}>
            <option value="normal">标准图</option><option value="large">大图</option><option value="small">小图</option></select>}
          {(filter||keyword||valueFilter)&&<button className="text-button" onClick={()=>{
            setValueFilter('');setFilter('');setKeyword('')
          }}>清空筛选</button>}
        </div>
        {mode==='gallery'?<Gallery {...{column,choose,byLine}} active={item} rows={visible}/>:
          <Matrix columns={variables} rows={visible} {...{byLine,byId,current,choose,scale}} active={column?.key} issues={mode==='issues'}/>}
        <div className="ws-table-foot"><span>显示 {visible.length} / {rows.length} 条输入</span>
          <span>{mode==='gallery'?'按当前稿完整取值统计，点击编号反查原图':'横线表示不属于该通式，点击片段查看原图位置'}</span></div>
      </section>
      {visible.includes(current)?<Inspector key={current.line} {...{workspace,current,column,cell,item,edit,highlight,setHighlight,choose}}
        columns={variables} row={byLine.get(current.line)} onAssign={setAssignmentGroup} onCut={()=>setDialog('cut')}
        nextIssue={nextIssue} onRename={()=>setDialog('rename')}/>:
        <aside className="ws-inspector v2-panel">
          <h2>取代基与来源</h2>
          {visible.length?<><p>已选编号不在当前筛选结果中。点击左侧编号或片段继续核对。</p>
            <button className="button secondary" onClick={()=>choose(visible[0])}>核对第一条结果</button></>:
            <p>当前筛选没有输入需要核对。</p>}
        </aside>}
    </div>
    {assignmentGroup&&<AssignmentDialog workspace={editing} row={current} group={assignmentGroup} onClose={()=>setAssignmentGroup('')}/>}
    {dialog==='merge'&&<MergeDialog workspace={workspace} onClose={()=>setDialog('')}/>}
    {dialog==='cut'&&<CutDialog workspace={editing} row={current} column={column} onClose={()=>setDialog('')}/>}
    {dialog==='word'&&<VariableExport {...{data,path}} initial={active} onClose={()=>setDialog('')}/>}
    {dialog==='rename'&&<RenameVariable workspace={editing} {...{column,path}} onClose={()=>setDialog('')}/>}
    {confirmation}
  </>
}

export default function VariableReview({workspace,openEditor}) {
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
  return <ReviewBody {...{workspace,openEditor,data,path}}/>
}

import {checkSummary,reviewLabels} from './status'
import {CandidateNote,DraftTools,FormulaEdit,PanelButtons,useBoard} from './DesignBoard'
import RenameVariable from './RenameVariable'
import MergeDialog from './MergeDialog'
import React, {Suspense, useEffect, useRef, useState} from 'react'
import {ArrowRight, Check, ChevronLeft, ChevronRight, Maximize, Focus,
  PencilLine, ScanLine, Search, Sparkles, ZoomIn, ZoomOut} from 'lucide-react'
import {Busy, Modal, Mol} from '../common'
import {issueName} from '../api'
import {ProjectDrawing} from '../BatchDrawing'
import {FormulaIntake,HistoryPicker} from './FormulaIntake'
import DrawingRecovery from './DrawingRecovery'
import VariableReview from './VariableReview'
import {Comparison, RepresentativeTools, useRepresentatives} from './Representatives'
import './review.css'
import Stage1ClaimPreview from '../Stage1ClaimPreview'
import WritingDesk from './WritingDesk'
import {Ideas,SaveIdea} from './Ideas'
import {VariableMap,SavedPanel,useSavedVariables} from './VariableMap'
import {saveCombinationLimits} from '../Stage1Save'
import {DesignList,AutoTools,useDesignChoice} from './DesignOptions'

const modes = [
  ['provided','我已有通式','导入或手绘已知通式',PencilLine],
  ['representative','从代表分子开始','从清单选分子，指定母核',ScanLine],
  ['auto','全自动生成','仅需清单，生成一式或分组',Sparkles],
]

function InputList({batch,row,navigate,review,search,summary,onOptions}){
  const {query,setQuery,filter,setFilter}=search
  const statuses=new Map(review?.rows.map(r=>[r.line,r.status]))
  const items=batch.records.filter(item=>{
    if(query.trim()&&query.trim()!==item.id)return false
    const status=statuses.get(item.line)
    if(filter==='issue')return item.problems.length
    if(!review||filter==='all')return true
    return filter==='out'?status==='unassigned':!['verified','invalid','unassigned'].includes(status)
  })
  const list=useRef()
  useEffect(()=>{
    list.current?.querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'})
  },[row.line,query,filter])
  return <aside className="v2-panel v2-list">
    <div className="v2-row"><h3>原始化合物</h3>{(query||filter!=='all')&&<span className="v2-meta">找到 {items.length} / {batch.records.length} 条</span>}</div>
    {onOptions&&<button className="text-button" onClick={onOptions}>返回比较方案</button>}
    {summary}
    <label className="v2-search"><Search size={16}/><input type="search" aria-label="精确搜索编号" value={query}
      onChange={e=>setQuery(e.target.value)} placeholder="按原编号精确查找"
      onKeyDown={e=>{if(e.key==='Enter'&&items.length===1) navigate({line:items[0].line})}}/></label>
    <select aria-label="筛选输入" value={review||filter==='issue'?filter:'all'} onChange={e=>setFilter(e.target.value)}>
      <option value="all">所有输入</option><option value="issue">输入异常</option>
      {review&&<><option value="pending">待核对</option><option value="out">未匹配</option></>}
    </select>
    <div ref={list} className="v2-list-body">
      {!items.length&&<p>没有符合条件的编号。</p>}
      {items.map(item=><button type="button" key={item.line} className="v2-sample"
        aria-label={'查看分子 '+(item.id||'第 '+item.line+' 行')} aria-pressed={item.line===row.line}
        onClick={()=>navigate({line:item.line})}>
        <Mol compact smiles={item.key} alt={'结构 '+item.id}/>
        <span><strong>{item.id||'第 '+item.line+' 行'}</strong>
          {item.problems.length>0?<small className="v2-warn">输入异常</small>:review?
            statuses.get(item.line)!=='verified'&&<small>{reviewLabels[statuses.get(item.line)]}</small>:!!item.warnings?.length&&<small className="v2-warn" title={item.warnings.map(k=>issueName[k]||k).join('，')}>
              {item.warnings.includes('unspecified_stereo')?'未标手性/顺反':'输入待核对'}</small>}
        </span>
        {row.line===item.line&&<Check size={15}/>}
      </button>)}
    </div>
  </aside>
}

function StructureView({row,group,atoms,batch,navigate,children,workspace,control,board}) {
  const [zoom,setZoom]=useState(1)
  const frame=useRef()
  const drag=useRef(null)
  function pan(e){
    if(!drag.current)return
    e.currentTarget.scrollLeft=drag.current.left+drag.current.x-e.clientX
    e.currentTarget.scrollTop=drag.current.top+drag.current.y-e.clientY
  }
  const position=batch.records.indexOf(row)
  useEffect(()=>setZoom(1),[row.line,group?.core])
  const title=group?.name||'原始分子 '+(row.id||'第 '+row.line+' 行')
  return <section className="v2-panel v2-structure" ref={frame}>
    <div className="v2-row"><h3>{title}</h3>
      <div className="v2-tools">
        <PanelButtons board={board}/>
        <span className="v2-tools-sep" aria-hidden="true"/>
        <button className="v2-icon" aria-label="缩小" disabled={zoom<=.5} onClick={()=>setZoom(z=>z-.25)}><ZoomOut size={16}/></button>
        <span>{Math.round(zoom*100)}%</span>
        <button className="v2-icon" aria-label="放大" disabled={zoom>=2} onClick={()=>setZoom(z=>z+.25)}><ZoomIn size={16}/></button>
        <button className="v2-icon" aria-label="还原大小" onClick={()=>setZoom(1)}><Focus size={16}/></button>
        {document.fullscreenEnabled&&<button className="v2-icon" aria-label="切换全屏" onClick={()=>
          (document.fullscreenElement?document.exitFullscreen():frame.current.requestFullscreen()).catch(()=>{})}><Maximize size={15}/></button>}
      </div>
    </div>
    <div className="v2-graph" style={{cursor:zoom>1?'grab':'default'}} onPointerDown={e=>{
      if(zoom<=1||e.target.closest('.vf-point'))return
      e.preventDefault()
      e.currentTarget.setPointerCapture(e.pointerId)
      drag.current={left:e.currentTarget.scrollLeft,top:e.currentTarget.scrollTop,x:e.clientX,y:e.clientY}
    }} onPointerMove={pan} onLostPointerCapture={()=>{drag.current=null}}>
      <div className="v2-zoom" style={{width:zoom*100+'%',height:zoom*100+'%'}}>
        {control&&group?<VariableMap {...{workspace,group}} active={control.current?.key} onChoose={site=>{control.setChoice(site);board.toggle('right',false)}}/>:
          <Mol smiles={group?.core||row.key} alt={title} atoms={group?null:atoms}
            xSites={group?.x_sites||(group?.x1?1:0)}/>}
      </div>
    </div>
    {!group&&<div className="v2-pager">
      <button className="v2-icon" aria-label="上一分子" disabled={!position}
        onClick={()=>navigate({line:batch.records[position-1].line})}><ChevronLeft size={16}/></button>
      <span>{position+1} / {batch.records.length}</span>
      <button className="v2-icon" aria-label="下一分子" disabled={position===batch.records.length-1}
        onClick={()=>navigate({line:batch.records[position+1].line})}><ChevronRight size={16}/></button>
    </div>}
    {children}
  </section>
}



function CurrentStatus({workspace}) {
  const {state:{version,batch}}=workspace
  if(!version) return <p>请先在通式设计中创建基础稿。</p>
  if(version.job.status==='failed') return <p role="alert">{version.job.error}</p>
  if(!version.job.result) return <Busy>正在核算整稿…</Busy>
  const outcome=version.job.result
  const summary=checkSummary({outcome,records:batch.records})
  return <div className="v2-stats">
    <span>整稿还原 <b>{summary.restored??'—'} / {summary.inputs}</b></span>
    {summary.applied!=null&&<><span>本图采用 <b>{summary.applied}</b></span>{summary.retained>0&&<span>沿用原组 <b>{summary.retained}</b></span>}</>}
  </div>
}

function ToDesign({workspace}) {
  return <div className="v2-empty"><CurrentStatus workspace={workspace}/>
    <button className="button primary" onClick={()=>workspace.navigate({step:'design'})}>返回通式设计</button></div>
}

export function Bench({workspace,actions,summary,tools:{StructureEditor,EditorErrorBoundary}}) {
  const {root,state:{version,batch,design},navigate,cursor,busy,refresh}=workspace
  const [editor,setEditor]=useState(null)
  const [dismissals,setDismissals]=useState(0)
  const [query,setQuery]=useState('')
  const [filter,setFilter]=useState('all')

  const board=useBoard(workspace)
  const [dialog,setDialog]=useState('')
  const drawing=useRef()
  const {designVisit}=workspace
  const checking=cursor.step==='check'
  const mode=version&&designVisit?.mode!==cursor.mode?'provided':cursor.mode
  const representative=mode==='representative'
  const automatic=mode==='auto'
  const currentView=!!version&&(!automatic&&!representative||board.peek)
  const comparison=useRepresentatives(workspace,representative&&!currentView)
  const choices=useDesignChoice(workspace)
  const {index,setIndex,groups}=choices
  const candidate=choices.single?choices.choice?.group:groups[index]
  const savedGroups=version?.revision.data.groups||[]
  const assigned=r=>!r.problems.length&&savedGroups.find(g=>Object.hasOwn(g.assignments,r.id))
  const cursorRow=batch.records.find(r=>r.line===cursor.line)||batch.records.find(r=>!r.problems.length)||batch.records[0]
  // Keep the selected series if it has a formula. A review cursor can point at
  // an exception, so land on a genuinely assigned row until a row is requested.
  const row=currentView&&!checking&&designVisit?.line!==cursorRow.line&&!assigned(cursorRow)
    ?batch.records.find(assigned)||cursorRow:cursorRow
  const saved=assigned(row)
  const group=checking?null:currentView?saved:automatic?candidate:null
  const compare=automatic&&design?.status==='done'&&!currentView
  const ready=version?.job.status==='done'
  const locked=busy||!batch.valid||!!(version&&(!ready||version.revision.reviewed_at||version.revision.stage!==1))
  const editCurrent=currentView&&saved&&!locked?()=>{
    if(document.fullscreenElement?.matches('.v2-structure'))document.exitFullscreen().catch(()=>{})
    drawing.current.openCanvas(null,saved)
  }:null
  const drawBlank=()=>drawing.current.openCanvas(null)
  const revisionId=version?.revision.id
  const savedControl=useSavedVariables(workspace,group,currentView&&!checking,line=>{
    setQuery('');setFilter('all');board.toggle('left',false)
    navigate({line})
  })
  const closeDialog=()=>setDialog('')
  const selected=savedControl.data?.rows.find(r=>r.line===row.line)
  const showInputs=()=>{board.setInputs(true);board.toggle('left',false)}
  function selectRow(change){
    if(compare&&!choices.single&&change.line!=null){
      const r=batch.records.find(r=>r.line===change.line)
      const i=r&&!r.problems.length?groups.findIndex(g=>Object.hasOwn(g.assignments,r.id)):-1
      if(i>=0&&index!==i)setIndex(i)
    }
    navigate(change)
  }

  const cancelEditor=()=>{editor?.options?.onCanvasCancel?.();setEditor(null)}
  const openEditor=(value,onSave,options)=>setEditor({value,onSave,options,
    draft:options?.batchChoices&&globalThis.crypto?.randomUUID?{
      path:root+'/batches/'+batch.id+'/workspace/canvases',head:revisionId||null,editor:crypto.randomUUID()
    }:undefined})
  return <>
    {/* Imported structures and cut diagrams include a white background. Map
        colored ink to black without changing their coordinate overlays. */}
    <svg width="0" height="0" aria-hidden="true" style={{position:'absolute'}}>
      <defs><filter id="structure-ink" colorInterpolationFilters="sRGB">
        <feColorMatrix values="1 1 1 0 -2  1 1 1 0 -2  1 1 1 0 -2  0 0 0 1 0"/>
      </filter></defs>
    </svg>
    {checking?(ready?<VariableReview key={revisionId} {...{workspace,openEditor,actions}}/>:
      <section className="v2-panel v2-review">{actions}<ToDesign workspace={workspace}/></section>):<>
    <div className="v2-design-bar"><div className="v2-modebar v2-modes" role="group" aria-label="通式设计模式">
      {modes.map(([id,name,hint,Icon])=>{
        const label=version&&id==='provided'?'当前稿通式':name
        const desc=version&&id==='provided'?'查看、编辑或导入通式':
          version&&id==='representative'?'选择母核，重新设计通式':hint
        const active=(currentView?'provided':mode)===id
        return <button key={id} aria-label={label} aria-pressed={active} disabled={busy}
        title={label+'：'+desc}
        onClick={()=>{board.reset();comparison.handoff&&id!=='representative'?comparison.leaveTransfer(id):navigate({mode:id})}}>
        <span className="v2-mode-icon" aria-hidden="true"><Icon size={16}/></span>
        <span className="v2-mode-text"><strong>{label}</strong><small>{desc}</small></span>
        {active&&<Check size={15} className="v2-mode-check" aria-hidden="true"/>}
        </button>
      })}
      {representative&&comparison.handoff&&<button className="ds-return" disabled={busy}
        onClick={()=>comparison.leaveTransfer()}>返回原自动方案</button>}
    </div>
      <Ideas {...{workspace,drawing,locked}}/>
      {actions}
    </div>
    {comparison.shown?<Comparison {...{batch,row,drawing,locked,comparison}}/>:<div className={board.className}>
      {compare&&!board.inputs?<DesignList {...{workspace,groups,index,choices}} onInputs={showInputs}/>:
        <InputList {...{row,batch,summary}} navigate={selectRow} review={compare?null:savedControl.data}
          onOptions={compare?()=>board.setInputs(false):null} search={{query,setQuery,filter,setFilter}}/>}
      <StructureView {...{row,group,batch,workspace,board}} navigate={selectRow} control={currentView?savedControl:null}>
        <div className="v2-caption">
          {row.problems.length?row.problems.map(k=>issueName[k]||k).join('，'):
            currentView?<span>编号 {row.id}{selected?selected.status!=='verified'&&' · '+reviewLabels[selected.status]:!saved&&' · 未分配通式'}
              {selected?.locked?' · 切口已锁定':''}</span>:
            compare&&board.inputs&&candidate?<CandidateNote row={row} group={candidate} groups={groups} choice={choices.choice}/>:
            group?'候选预览':
            null}
          {ready&&(automatic||representative)&&<button className="text-button" onClick={()=>{board.togglePeek();board.toggle('right',false)}}>
            {currentView?'返回'+(automatic?'自动方案':'代表分子'):'查看当前稿通式'}</button>}
        </div>
        <DraftTools {...{workspace,locked}} group={currentView?saved:null} onEdit={editCurrent} merge={()=>setDialog('merge')}/>
      </StructureView>
      <aside className="v2-panel v2-side vb-side" key={currentView?'saved':cursor.mode}>
          {!!row.problems.length&&<button className="button secondary small" onClick={()=>navigate({step:'import',line:row.line})}>
            源文件第 {row.line} 行 · 查看输入清单</button>}
          <DrawingRecovery key={[batch.id,revisionId,dismissals].join('/')} {...{workspace,drawing,locked}} compact={!currentView&&(automatic||representative)}/>
          {automatic&&!currentView?<AutoTools showGroupSelect={board.panels.left||board.inputs||groups.length>6} key={workspace.state.slot} {...{workspace,groups,index,setIndex,drawing,locked,choices,comparison}}/>:representative&&!currentView?
            <RepresentativeTools {...{row,batch,navigate,drawing,locked,comparison}}/>:<>
              {editCurrent&&<FormulaEdit onEdit={editCurrent}/>}
              {currentView&&<SavedPanel key={saved?.name||'none'} control={savedControl} row={row} locked={locked}
                onRename={()=>setDialog('rename')} onRules={()=>workspace.open('variables',null,1,saved.name)}/>}
              {currentView&&!saved&&<p>此行未分配到通式，画布显示原始输入。</p>}
              {currentView&&!locked&&!savedControl.columns.length&&<button className="text-button"
                onClick={()=>workspace.open('variables',null,1,saved?.name)}>高级变量设置</button>}
              {currentView&&saved?.attachment&&<div className="ws-config">
                <strong>可变连接位点 · 主图位置 {saved.attachment.landing.join('、')}</strong>
                <small>当前显示该编号的具体连接图。等价位置只显示一个代表。</small>
                <button className="text-button" disabled={locked} onClick={()=>drawing.current.openFormula({...saved,pickPositions:true})}>查看主图和可变连接位点</button>
              </div>}
              {currentView&&saved&&<button className="button secondary" disabled={locked} onClick={()=>drawing.current.openFormula(saved,true)}>按原图重新匹配</button>}
              {version?<details className="v2-replace" onKeyDown={e=>{
                if(e.key==='Escape'&&e.currentTarget.open&&!e.target.closest('[role=dialog]')){
                  e.currentTarget.open=false
                  e.currentTarget.querySelector('summary').focus()
                }
              }}>
                <summary>换通式</summary>
                <FormulaIntake key={revisionId} drawing={drawing} locked={locked} secondary/>
                <button className="button secondary" disabled={locked} onClick={e=>{
                  e.currentTarget.closest('details').open=false
                  drawBlank()
                }}><PencilLine size={16}/>从空白开始绘制</button>
                <HistoryPicker workspace={workspace} disabled={busy} onUse={locked?null:g=>drawing.current.openFormula(g)}/>
              </details>:<>
                <FormulaIntake key={batch.id} drawing={drawing} locked={locked}/>
                <button className="button secondary" disabled={locked} onClick={drawBlank}><PencilLine size={16}/>绘制通式</button>
                <details className="v2-replace"><summary>高级设置</summary>
                  <button className="text-button" disabled={locked} onClick={()=>workspace.open('scaffold')}>指定骨架拆分</button>
                  <HistoryPicker workspace={workspace} disabled={busy} onUse={locked?null:g=>drawing.current.openFormula(g)}/>
                </details>
              </>}
            </>}
          {version?.revision.reviewed_at&&<p>已审核版本只读。另存可编辑基础稿后可继续调整。</p>}
          {!batch.valid&&<p role="alert">请检查清单，当前没有可计算的输入。</p>}
          {version&&<div className="v2-lower"><CurrentStatus workspace={workspace}/>
            <button className={editCurrent?'button secondary':'button primary'} onClick={()=>navigate({step:'check'})}>核对取代基 <ArrowRight size={16}/></button></div>}
      </aside>
    </div>}
    <ProjectDrawing drawingRef={drawing} {...{root,batch,version}} actor={workspace.actor} onDismiss={()=>setDismissals(n=>n+1)}
      saveIdea={(jobId,expectedHead)=><SaveIdea key={jobId} {...{jobId,expectedHead}} path={root+'/batches/'+batch.id}/>}
      openEditor={openEditor} onSaved={(_,options)=>refresh(options?.openDocument?'document':'check')} disabled={locked} autoAdvice={workspace.state.chain_ai_auto}/>
    </>}
    {dialog==='merge'&&!locked&&<MergeDialog workspace={workspace} onClose={closeDialog}/>}
    {dialog==='rename'&&savedControl.current&&!locked&&<RenameVariable workspace={workspace}
      path={savedControl.url} column={savedControl.current} onClose={closeDialog}/>}
    {editor&&<EditorErrorBoundary onClose={cancelEditor}>
      <Suspense fallback={<Modal title="打开画布" onClose={cancelEditor}><Busy>正在加载结构编辑器…</Busy></Modal>}>
      <StructureEditor {...editor.options} canvasDraft={editor.draft} value={editor.value} onClose={cancelEditor}
          onSave={async(value,checkCanvas)=>{await editor.onSave(value,checkCanvas);setEditor(null)}}/>
      </Suspense></EditorErrorBoundary>}
  </>
}

export function Review({workspace,actions}) {
  const {state:{batch,version},root,cursor,navigate}=workspace
  const [scopeGroup,setScopeGroup]=useState(null)
  const scopeView=cursor.step==='scope'
  const [editing,setEditing]=useState(false)
  const [running,setRunning]=useState(false)
  const path=root+'/revisions/'+version?.revision.id
  async function toggleLimits(enable,previewId) {
    setEditing(true)
    try {
      await saveCombinationLimits(root,version.revision.id,enable,previewId,()=>workspace.refresh(cursor.step))
    } finally {setEditing(false)}
  }
  const ref=useRef()

  const ready=version?.stage1_draft&&version.job.status==='done'
  if(!ready)return <section className="v2-panel v2-review">{actions}<ToDesign workspace={workspace}/></section>
  return <>
    <WritingDesk key={[version.revision.id,workspace.state.readSerial,workspace.cursor.step].join(':')} {...{workspace,scopeView,actions,running,setScopeGroup}} inspect={ref}/>
    {scopeView&&<section className="v2-panel v2-review wd-check">
      <div className="v2-row"><h2>组合范围</h2>
        {scopeGroup&&!version.revision.reviewed_at&&<button className="button secondary small"
          onClick={()=>workspace.open('limits',null,1,scopeGroup)}>修改允许组合</button>}
        <button type="button" className="button secondary small wd-return" onClick={e=>{
          const bar=e.currentTarget.closest('.wd-check').parentElement.querySelector('.wd-bar')
          bar?.scrollIntoView({block:'start'})
          bar?.querySelector('.wd-inspect')?.focus({preventScroll:true})
        }}>返回范围定义</button>
      </div>
      <Stage1ClaimPreview key={version.revision.id} navigationRef={ref} onScopeRunning={setRunning} initialPanel="scope" foldPaper draft={version.stage1_draft}
      source={batch} version={version} outcome={version.job.result} alignment={version.job.result.alignment}
      issueCount={batch.records.length-batch.valid} limitsEnabled={version.revision.data.write_combination_limits}
      limitsPath={path+'/combination-limits'} limitsBusy={editing}
      onToggleLimits={!version.revision.reviewed_at?toggleLimits:undefined}
      continuationPath={version.can_continue_scope?path+'/scope/continue':null}
      onScopeRefresh={()=>workspace.refresh(cursor.step)}
      onLocate={(id,line)=>navigate({step:'check',line:line||batch.records.find(row=>row.id===id)?.line||null})}/>
    </section>}
  </>
}

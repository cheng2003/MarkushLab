import React, {Suspense, useEffect, useRef, useState} from 'react'
import {ArrowRight, BookOpen, Check, ChevronLeft, ChevronRight, Maximize, Focus,
  PencilLine, ScanLine, Search, Sparkles, ZoomIn, ZoomOut} from 'lucide-react'
import {Busy, Modal, Mol} from '../common'
import {issueName} from '../api'
import BatchDrawing from '../BatchDrawing'
import {FormulaIntake,HistoryPicker} from './FormulaIntake'
import VariableReview from './VariableReview'
import {Comparison, RepresentativeTools, useRepresentatives} from './Representatives'
import './review.css'
import Stage1ClaimPreview from '../Stage1ClaimPreview'
import WritingDesk from './WritingDesk'
import {Ideas,SaveIdea} from './Ideas'
import {VariableMap,SavedPanel,useSavedVariables} from './VariableMap'
import {applyConfirmedChange} from '../Stage1Save'
import {DesignList,AutoTools,useDesignChoice} from './DesignOptions'

const modes = [
  ['provided','我已有通式',PencilLine],
  ['representative','从代表分子开始',ScanLine],
  ['auto','全自动生成',Sparkles],
]

function InputList({batch,row,navigate,verified}) {
  const [query,setQuery]=useState('')
  const [filter,setFilter]=useState('all')
  const items=batch.records.filter(item=>(!query.trim()||query.trim()===item.id)&&
    (filter==='all'||(filter==='issue'?item.problems.length:!verified?.has(item.id)||item.problems.length)))
  const list=useRef()
  useEffect(()=>{
    list.current?.querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'})
  },[row.line,query,filter])
  return <aside className="v2-panel v2-list">
    <div className="v2-row"><h3>原始化合物</h3><span className="v2-meta">{items.length} / {batch.records.length}</span></div>
    <label className="v2-search"><Search size={16}/><input type="search" aria-label="精确搜索编号" value={query}
      onChange={e=>setQuery(e.target.value)} placeholder="按原编号精确查找"
      onKeyDown={e=>{if(e.key==='Enter'&&items.length===1) navigate({line:items[0].line})}}/></label>
    <select aria-label="筛选输入" value={filter} onChange={e=>setFilter(e.target.value)}>
      <option value="all">所有输入</option><option value="issue">输入异常</option>
      {verified&&<option value="out">尚未验证还原</option>}
    </select>
    <div ref={list} className="v2-list-body">
      {!items.length&&<p>没有符合条件的编号。</p>}
      {items.map(item=><button type="button" key={item.line} className="v2-sample"
        aria-label={'查看分子 '+(item.id||'第 '+item.line+' 行')} aria-pressed={item.line===row.line}
        onClick={()=>navigate({line:item.line})}>
        <Mol compact smiles={item.key} alt={'结构 '+item.id}/>
        <span><strong>{item.id||'第 '+item.line+' 行'}</strong><small className={item.problems.length?'v2-warn':''}>
          {item.problems.length?'输入异常':verified?verified.has(item.id)?'还原一致':'待核对':item.warnings?.length?'立体未指定':'输入有效'}</small></span>
        {row.line===item.line&&<Check size={15}/>}
      </button>)}
    </div>
  </aside>
}

function StructureView({row,group,atoms,batch,navigate,children,workspace,control}) {
  const [zoom,setZoom]=useState(1)
  const board=useRef()
  const drag=useRef(null)
  function pan(e){
    if(!drag.current)return
    e.currentTarget.scrollLeft=drag.current.left+drag.current.x-e.clientX
    e.currentTarget.scrollTop=drag.current.top+drag.current.y-e.clientY
  }
  const position=batch.records.indexOf(row)
  useEffect(()=>setZoom(1),[row.line,group?.core])
  const title=group?.name||'原始分子 '+(row.id||'第 '+row.line+' 行')
  return <section className="v2-panel v2-structure" ref={board}>
    <div className="v2-row"><h3>{title}</h3>
      <div className="v2-tools">
        <button className="v2-icon" aria-label="缩小" disabled={zoom<=.5} onClick={()=>setZoom(z=>z-.25)}><ZoomOut size={16}/></button>
        <span>{Math.round(zoom*100)}%</span>
        <button className="v2-icon" aria-label="放大" disabled={zoom>=2} onClick={()=>setZoom(z=>z+.25)}><ZoomIn size={16}/></button>
        <button className="v2-icon" aria-label="还原大小" onClick={()=>setZoom(1)}><Focus size={16}/></button>
        {document.fullscreenEnabled&&<button className="v2-icon" aria-label="切换全屏" onClick={()=>
          (document.fullscreenElement?document.exitFullscreen():board.current.requestFullscreen()).catch(()=>{})}><Maximize size={15}/></button>}
      </div>
    </div>
    <div className="v2-graph" style={{cursor:zoom>1?'grab':'default'}} onPointerDown={e=>{
      if(zoom<=1||e.target.closest('.vf-point'))return
      e.preventDefault()
      e.currentTarget.setPointerCapture(e.pointerId)
      drag.current={left:e.currentTarget.scrollLeft,top:e.currentTarget.scrollTop,x:e.clientX,y:e.clientY}
    }} onPointerMove={pan} onLostPointerCapture={()=>{drag.current=null}}>
      <div className="v2-zoom" style={{width:zoom*100+'%',height:zoom*100+'%'}}>
        {control&&group?<VariableMap {...{workspace,group}} active={control.current?.key} onChoose={control.setChoice}/>:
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
  if(!version) return <p>保存第一版通式后，可核对每个编号的取代基与来源。</p>
  if(version.job.status==='failed') return <p role="alert">{version.job.error}</p>
  if(!version.job.result) return <Busy>正在核算整稿…</Busy>
  const outcome=version.job.result
  const summary=outcome.drawing_summary
  return <div className="v2-stats">
    <span>整稿还原 <b>{outcome.verified_ids?.length??'—'} / {batch.records.length}</b></span>
    {summary&&<><span>本图采用 <b>{summary.applied}</b></span><span>沿用原组 <b>{summary.retained}</b></span></>}
    <small>还原一致的分子仍需核对切口与变量归属。</small>
  </div>
}

function ToDesign({workspace}) {
  return <div className="v2-empty"><CurrentStatus workspace={workspace}/>
    <button className="button primary" onClick={()=>workspace.navigate({step:'design'})}>返回通式设计</button></div>
}

export function Bench({workspace,tools:{StructureEditor,EditorErrorBoundary,exampleBatches,exampleFormula}}) {
  const {root,state:{version,batch,design},navigate,cursor,busy,refresh}=workspace
  const [editor,setEditor]=useState(null)
  const [index,setIndex]=useState(0)

  const drawing=useRef()
  const comparison=useRepresentatives(workspace)
  const choices=useDesignChoice(workspace)
  const row=batch.records.find(r=>r.line===cursor.line)||batch.records.find(r=>!r.problems.length)||batch.records[0]
  const groups=design?.result?.candidates.flatMap(c=>c.groups)||[]
  const savedGroups=version?.revision.data.groups||[]
  const saved= savedGroups.find(g=>Object.hasOwn(g.assignments,row.id))||savedGroups[0]
  const checking=cursor.step==='check'
  const representative=cursor.mode==='representative'
  const automatic=cursor.mode==='auto'
  const group=checking||representative?null:automatic?(choices.choice?.group||groups[index]):saved
  const ready=version?.job.status==='done'
  const locked=busy||!batch.valid||!!(version&&(!ready||version.revision.reviewed_at||version.revision.stage!==1))
  const verified=ready?new Set(version.job.result.verified_ids):null
  const revisionId=version?.revision.id
  const savedControl=useSavedVariables(workspace,automatic?null:group)

  const openEditor=(value,onSave,options)=>setEditor({value,onSave,options,
    draft:options?.batchChoices&&globalThis.crypto?.randomUUID?{
      path:root+'/batches/'+batch.id+'/workspace/canvases',head:revisionId||null,editor:crypto.randomUUID()
    }:undefined})
  return <>
    {checking?(ready?<VariableReview key={revisionId} {...{workspace,openEditor}}/>:
      <section className="v2-panel v2-review"><ToDesign workspace={workspace}/></section>):<>
    <div className="v2-modebar">
      {modes.map(([id,label,Icon])=><button key={id} aria-pressed={cursor.mode===id} disabled={busy}
        onClick={()=>navigate({mode:id})}><Icon size={17}/>{label}</button>)}
      <Ideas {...{workspace,drawing,locked}}/>
    </div>
    {comparison.shown?<Comparison {...{batch,drawing,locked,comparison}}/>:<div className="v2-grid">
      {automatic&&design?.status==='done'?<DesignList {...{workspace,groups,index,setIndex,choices}}/>:
        <InputList {...{row,batch,navigate,verified}}/>}
      <StructureView {...{row,group,batch,navigate,workspace}} control={automatic?null:savedControl}>
        <div className="v2-caption">
          {row.problems.length?row.problems.map(k=>issueName[k]||k).join('，'):
            group?automatic?'候选预览 · 仅查看不会修改当前稿':'点图中变量查看取值 · 放大后可拖动':
            representative?'将所选分子带入画布，框选母核或点键切分。':'原始结构参考 · 可从右侧打开通式画布。'}
        </div>
      </StructureView>
      <aside className="v2-panel v2-side">

          {automatic?<AutoTools {...{workspace,groups,index,setIndex,drawing,locked,choices,comparison}}/>:representative?
            <RepresentativeTools {...{row,batch,navigate,drawing,locked,comparison}}/>:<>
              <h2>使用已有通式</h2>
              <SavedPanel control={savedControl}/>
              <p>载入 ChemDraw 文件或结构文本，核对变量后匹配整批。确认前保留当前稿。</p>
              {saved&&<button className="button primary" disabled={locked}
                onClick={()=>drawing.current.openCanvas(null,saved)}>编辑当前通式并重新匹配</button>}
              <FormulaIntake drawing={drawing} locked={locked}/>
              <button className="button secondary" disabled={locked} onClick={()=>drawing.current.openCanvas(null)}>
                <PencilLine size={16}/>绘制通式</button>
              <button className="button secondary" disabled={locked} onClick={()=>drawing.current.openBlank()}>输入通式或恢复暂存</button>
              {!version&&exampleBatches.has(batch.id)&&<button className="text-button" disabled={locked}
                onClick={()=>drawing.current.openFormula(exampleFormula(batch.id))}>载入示例通式进行匹配</button>}
              {saved&&<button className="text-button" disabled={locked} onClick={()=>drawing.current.openFormula(saved,true)}>按原图重新匹配</button>}
              <HistoryPicker workspace={workspace} disabled={busy} onUse={locked?null:g=>drawing.current.openFormula(g)}/>
            </>}
          {version?.revision.reviewed_at&&<p>当前版本已审核，请在经典工作台建立可编辑版本。</p>}
          {!batch.valid&&<p role="alert">请检查清单，当前没有可计算的输入。</p>}
          <div className="v2-lower"><h3>当前稿</h3><CurrentStatus workspace={workspace}/>
            {version&&<button className="button secondary" onClick={()=>navigate({step:'check'})}>核对取代基 <ArrowRight size={16}/></button>}</div>
      </aside>
    </div>}
    <BatchDrawing drawingRef={drawing} root={root} batchId={batch.id} revisionId={revisionId}
      records={batch.records} formulas={savedGroups} structureLocks={version?.structure_locks}
      saveIdea={(jobId,expectedHead)=><SaveIdea key={jobId} {...{jobId,expectedHead}} path={root+'/batches/'+batch.id}/>}
      openEditor={openEditor} onSaved={()=>refresh('check')} disabled={locked} autoAdvice={false}/>
    </>}
    {editor&&<EditorErrorBoundary onClose={()=>setEditor(null)}>
      <Suspense fallback={<Modal title="打开画布" onClose={()=>setEditor(null)}><Busy>正在加载结构编辑器…</Busy></Modal>}>
      <StructureEditor {...editor.options} canvasDraft={editor.draft} value={editor.value} onClose={()=>setEditor(null)}
          onSave={async(value,checkCanvas)=>{await editor.onSave(value,checkCanvas);setEditor(null)}}/>
      </Suspense></EditorErrorBoundary>}
  </>
}

export function Review({workspace}) {
  const {state:{batch,version},root,cursor,navigate}=workspace
  const scopeView=cursor.step==='scope'
  const [editing,setEditing]=useState(false)
  const path=root+'/revisions/'+version?.revision.id
  async function toggleLimits(enable,previewId) {
    setEditing(true)
    try {
      await applyConfirmedChange(root,version.revision.id,previewId)
      await workspace.refresh(cursor.step)
    } finally {setEditing(false)}
  }
  const ref=useRef()

  const ready=version?.stage1_draft&&version.job.status==='done'
  if(!ready)return <section className="v2-panel v2-review"><ToDesign workspace={workspace}/></section>
  return <>
    <WritingDesk key={version.revision.id} {...{workspace,scopeView}} inspect={ref}/>
    {scopeView&&<section className="v2-panel v2-review wd-check">
      <div className="v2-row"><h2>基础稿范围与组合核对</h2>
        <a className="button secondary" href="/?classic=1"><BookOpen size={16}/>案例参考与高级分层</a>
      </div>
      <Stage1ClaimPreview key={version.revision.id} navigationRef={ref} initialPanel="scope" draft={version.stage1_draft}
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

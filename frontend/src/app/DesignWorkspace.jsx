import { reviewLabel } from './workspaceStatus'
import {stored,remember} from '../features/claims/writing/writingOptions'
import React, {useCallback, useEffect, useRef, useState} from 'react'
import { ArrowRight, CirclePlus, Download, History, Hexagon, UploadCloud, X, ZoomIn } from 'lucide-react'
import {api, issueName} from '../services/api'
import template from '../molecules-template.xlsx?url'
import {Busy, Modal, Mol} from '../components/WorkbenchUi'
import {useWorkspaceGuard} from '../components/useWorkspaceGuard'
import DraftHandoff from '../features/projects/DraftHandoff'
import RevisionActions from '../features/revisions/RevisionActions'
import {useWorkspace} from './useWorkspace'
import {useSelectedEvidence} from '../features/documents/useSelectedEvidence'
import {Bench, Review} from './Workbench'
import {FormulaIntake, HistoryPicker} from '../features/formulas/design/FormulaIntake'
import {DraftAccess, SystemDraft} from '../features/revisions/DraftAccess'
import {AccountMenu,ProjectMenu,ProjectPicker} from '../features/projects/ProjectMenu'
import StageNavigation,{StageTabs,draftNames,useStageNavigation} from './StageNavigation'
import './workspace.css'
import '../features/projects/project.css'
import './stageOneActions.css'

const ProjectTools=React.lazy(()=>import('../features/projects/ProjectTools'))

function ImportPanel({onImport,busy,project}) {
  const file = useRef()
  const [over,setOver] = useState(false)
  return <section className="v2-intro">
    <div className="v2-copy">
      <h1>导入化合物</h1>
      <div className={'v2-drop'+(over?' over':'')} onDragOver={e=>{e.preventDefault();setOver(true)}}
        onDragLeave={()=>setOver(false)} onDrop={e=>{
          e.preventDefault(); setOver(false)
          if(!busy && e.dataTransfer.files.length) onImport(e.dataTransfer.files[0])
        }}>
        <UploadCloud size={33} strokeWidth={1.6}/>
        <strong>拖入 Excel（.xlsx）或 CSV 文件</strong>
        <span>包含编号和 SMILES 两列，文件不超过 5 MB</span>
        <input ref={file} type="file" aria-label="导入清单" hidden accept=".csv,.xlsx" onChange={e=>{
          const picked=e.target.files[0]; e.target.value=''; if(picked) onImport(picked)
        }}/>
        <button className="button primary" disabled={busy} onClick={()=>file.current.click()}>
          {busy?'正在校验…':'选择文件'}<ArrowRight size={16}/></button>
        <a href={template} download="markush-molecules-template.xlsx"><Download size={15}/>下载空白 Excel 模板</a>
      </div>
      <small>{project?'导入后保存在当前项目。':'导入后自动新建项目。'}请仅导入获授权的数据。</small>
    </div>
  </section>
}

function InputSummary({batch}){
  return <span className="v2-input-stats">
    <span>{batch.records.length} 条输入{batch.valid<batch.records.length&&' · 有效 '+batch.valid+' 条'}</span>
    {batch.unique!==batch.records.length&&<span>{batch.unique} 种结构{batch.valid>batch.unique&&' · 重复 '+(batch.valid-batch.unique)+' 条'}
      {batch.valid<batch.records.length&&' · 异常 '+(batch.records.length-batch.valid)+' 条'}</span>}
  </span>
}

const readOnlyImage = { atoms: undefined, ownership: undefined, onEdit: undefined, editLabel: undefined }

/** @typedef {{ line: number, id: string, key: string }} InputStructure */
/** @param {{ row: InputStructure, onClose: () => void }} props */
function InputPreview({ row, onClose }) {
  const dialog = useRef(/** @type {HTMLDialogElement | null} */ (null))
  useEffect(() => {
    dialog.current?.showModal()
  }, [])
  const title = '原始结构 · ' + (row.id || '缺少编号') + ' · 第 ' + row.line + ' 行'
  return (
    <dialog
      ref={dialog}
      className="modal wide input-preview"
      aria-label={title}
      onClose={onClose}
      onClick={(event) => {
        if (event.target === event.currentTarget) event.currentTarget.close()
      }}
    >
      <header>
        <h2>{title}</h2>
        <button
          type="button"
          className="icon-button"
          aria-label="关闭"
          onClick={() => dialog.current?.close()}
        >
          <X size={20} />
        </button>
      </header>
      <div className="scheme-original">
        <Mol {...readOnlyImage} smiles={row.key} alt={title} />
      </div>
    </dialog>
  )
}

function Inputs({batch,navigate,header,line}) {
  const [query,setQuery]=useState(()=>batch.records.find(r=>r.line===line&&r.problems.length)?.id||'')
  const [filter,setFilter]=useState('all')
  const [selected,setSelected]=useState(line)
  const [preview, setPreview] = useState(/** @type {InputStructure | null} */ (null))
  const seen=new Map()
  const duplicates=new Map()
  for(const row of batch.records){
    if(row.problems.length||!row.key)continue
    if(seen.has(row.key))duplicates.set(row.line,seen.get(row.key))
    else seen.set(row.key,row.id)
  }
  const checks=[
    ['error','输入异常',r=>r.problems.length>0],
    ['warning','构型待核对',r=>r.warnings?.includes('unspecified_stereo')],
    ['repeat','重复结构',r=>duplicates.has(r.line)],
  ].map(([key,label,test])=>({key,label,test,count:batch.records.filter(test).length})).filter(c=>c.count)
  const active=checks.find(c=>c.key===filter)
  const id=query.trim()
  const rows=batch.records.filter(r=>(!id||r.id===id)&&(!active||active.test(r)))
  const controls=batch.records.length>8||checks.length>0
  const chosen=rows.find(r=>r.line===selected&&!r.problems.length)
  return <section className="v2-panel v2-inputs">
    <div className="v2-row"><div><h2>输入清单</h2><p>{batch.filename} · <InputSummary batch={batch}/></p></div>
      {chosen&&<button className="button secondary" onClick={()=>navigate({line:chosen.line,mode:'representative',step:'design'})}>用 {chosen.id} 作代表分子</button>}
    </div>
    {controls&&<div className="input-find">
      <input type="search" aria-label="查找输入编号" placeholder="精确查编号" value={query} onChange={e=>setQuery(e.target.value)}/>
      {checks.map(c=><button type="button" key={c.key} className="ws-pill" aria-pressed={filter===c.key}
        onClick={()=>setFilter(filter===c.key?'all':c.key)}>{c.label} {c.count}</button>)}
      {checks.some(c=>c.key==='error')&&<button type="button" className="button secondary small"
        disabled={header.locked} onClick={()=>header.adding('retry')}>新建项目重导</button>}
      {(active||query)&&<><span>显示 {rows.length} / {batch.records.length} 条</span>
        <button className="text-button" onClick={()=>{setQuery('');setFilter('all')}}>清除筛选</button></>}
    </div>}
    <div className="v2-scroll" key={filter+':'+id}><table><thead><tr><th>原始行</th><th>编号</th><th>原始结构</th>{!!checks.length&&<th>输入检查</th>}</tr></thead>
      <tbody>{rows.map(row=><tr key={row.line}><td>{row.line}</td><td><label>
          <input type="radio" name="representative" disabled={!!row.problems.length} checked={chosen===row}
            onChange={()=>setSelected(row.line)}/> {row.id||'缺少编号'}</label></td>
                <td>
                  {row.key ? (
                    <button
                      type="button"
                      className="input-zoom"
                      aria-haspopup="dialog"
                      aria-label={'放大原始结构 ' + row.id + ' 第 ' + row.line + ' 行'}
                      title="点击放大原始结构"
                      onClick={() => setPreview(row)}
                    >
                      <Mol {...readOnlyImage} compact smiles={row.key} alt={'输入 ' + row.id} />
                      <ZoomIn size={16} />
                    </button>
                  ) : (
                    <Mol {...readOnlyImage} smiles={row.key} alt="结构待确认" />
                  )}
                </td>
        {!!checks.length&&<td>{row.problems.concat(row.warnings||[],duplicates.has(row.line)?['与编号 '+duplicates.get(row.line)+' 结构重复']:[]).map(key=>issueName[key]||key).join('，')}</td>}</tr>)}</tbody>
    </table>{!rows.length&&<p className="ws-empty">没有符合条件的编号。</p>}</div>
      {preview && <InputPreview row={preview} onClose={() => setPreview(null)} />}
  </section>
}

function WorkspaceHeader({header,user,state,route,open,onDelete,onLogout,manager,refresh,busy,problem,onStage}){
  const {projects,project,choose,adding,logout,locked}=header
  return <header className="v2-top">
    <div className="v2-brand"><Hexagon size={26} strokeWidth={2.6}/><span>MarkushLab</span></div>
    {project&&<ProjectPicker {...{projects,project,adding}} disabled={locked}
      choose={id=>id===project&&problem?refresh():choose(id)}/>}
    {!project&&<button className="v2-plain v2-add" aria-label="新建项目" title="新建项目" disabled={!projects||locked}
      onClick={adding}><CirclePlus size={17}/><span>新建项目</span></button>}
    <StageTabs stage={route.preparing?2:route.stage} state={state} onStage={onStage} loading={!projects||!!project&&!state}/>
    {state&&<>
      <button className="v2-plain v2-history" title="版本记录" aria-label="版本记录"
        onClick={()=>open('history')}><History size={16}/><span>版本记录</span></button>
      <ProjectMenu project={state.project} {...{user,open,onDelete,onLogout,manager,refresh}} refreshing={busy}/>
    </>}
    <AccountMenu {...{user,logout,locked}}/>
  </header>
}

function Project({id,user,onLogout,onImport,importing,tools,onDelete,header,children}){
  const workspace=useWorkspace(id,onLogout,user.id)
  const {state,problem,busy,refresh}=workspace
  const [refs,setRefs]=useSelectedEvidence(workspace,user.id)
  const previewCache=useRef(null)
  const reviewTarget=useRef(null)
  // Project tools can unmount while evidence is being saved. Keep invalidation
  // above those tools so a late preview or a restored tab cannot mask an edit.
  const [evidenceEdits,setEvidenceEdits]=useState({})
  function onEvidenceSaved(id){
    setEvidenceEdits(prev=>({...prev,[id]:(prev[id]||0)+1}))
  }
  const [draftId,setDraftId]=useState(null)
  const [copy,setCopy]=useState(null)
  const [copying,setCopying]=useState(false)
  const [copyError,setCopyError]=useState('')
  const batch=state?.batch
  const revision=state?.version?.revision
  const stage=revision?.stage
  const handoff=state?.draft_pending
  const manager=state?.project.can_manage===true
  const {rememberAccess}=header
  useEffect(()=>{
    if(typeof state?.project.can_manage==='boolean')rememberAccess(id,state.project.can_manage)
  },[id,state?.project.can_manage,rememberAccess])
  const layering=state?.layering_enabled===true
  const route=useStageNavigation(workspace,'markushlab.panel.'+user.id+'.'+id)
  const {tool,selected,step,filter,primary,blocked,close}=route
  const basic=route.stage===1&&!route.inHistory&&(!stage||stage===1)
  const visitKey=revision?.id?JSON.stringify(['visited-steps',user.id,id,batch?.id,revision.id]):''
  const [visitedMap,setVisitedMap]=useState({})
  const visited=visitKey?(visitedMap[visitKey]||(()=>{try{return JSON.parse(sessionStorage.getItem(visitKey))||{}}catch{return {}}})()):{}
  useEffect(()=>{
    if(!visitKey||!basic||tool||!['check','scope','document'].includes(step))return
    if(visited[step])return
    const next={...visited,[step]:true}
    setVisitedMap(prev=>({...prev,[visitKey]:next}))
    try{sessionStorage.setItem(visitKey,JSON.stringify(next))}catch{}
  },[visitKey,basic,tool,step])
  // Keep per-mode navigation private to this tab. The project cursor still
  // serializes the active step, including explicit jumps from review/import.
  const designKey=JSON.stringify(['design-positions',user.id,id,batch?.id])
  const [positions,setPositions]=useState(null)
  const saved=positions?.key===designKey?positions:stored(designKey,{})
  const visit=step==='design'&&saved.visit?.head===revision?.id?saved.visit:null
  const designMode=revision&&step==='design'&&visit?.mode!==workspace.cursor?.mode?'provided':workspace.cursor?.mode||'provided'
  // Keep unsubmitted files and parsed input in the batch's mounted form. No
  // structure, filename or free text belongs in the saved navigation cursor.
  const drawing=useRef()
  const [designDialog,setDesignDialog]=useState('')
  const [importVersion, setImportVersion] = useState(0)
  const imports = {
    path: user.local_preview ? '' : workspace.root + '/batches/' + batch?.id + '/workspace/formulas',
    version: importVersion,
    refresh: () => setImportVersion((n) => n + 1),
  }
  const locked=busy||!batch?.valid||!!(revision&&(
    state.version.job.status!=='done'||revision.reviewed_at||revision.stage!==1))
  const manual=basic&&!tool&&step==='design'&&designMode==='provided'
  const onManualCheck = manual && !locked && !revision ? () => open('scaffold') : null
  useEffect(()=>{setDesignDialog('')},[user.id,id,batch?.id,manual])
  const viewing=basic&&!!draftId&&!tool&&draftId===revision?.id&&!!state?.version?.stage1_draft
  function open(...args){setDraftId(null);route.open(...args)}
  function changeStep(change,{temporary=false}={}){
    if(batch&&(change.step||step)==='design'){
      // A newly adopted revision opens on its actual structure. Revisiting
      // another mode restores its own last molecule unless a row was requested.
      const mode=change.mode||(change.step&&revision?'provided':
        revision?visit?.mode||'provided':workspace.cursor.mode)
      const lines={...saved.lines}
      if(change.line!=null&&!temporary)lines[mode]=change.line
      const line=change.line??lines[mode]??null
      // Returning from the review table should show a saved structure even
      // if the last manually inspected row was an unmatched exception.
      const entry=change.step&&!change.mode&&revision&&change.line==null
      if(change.mode||change.step)change={...change,mode,line}
      const next={key:designKey,lines,visit:{head:revision?.id,mode,line:entry?null:line}}
      remember(designKey,next)
      setPositions(next)
    }
    if(change.step)reviewTarget.current=change.step==='check'&&change.line!=null?{revision:revision?.id,line:change.line}:null
    setDraftId(null)
    route.changeStep(change)
  }
  function askCopy(){
    setCopyError('');setCopy(revision.id)
  }
  async function fork(){
    if(copying)return
    setCopying(true)
    try{
      await api(workspace.root+'/revisions/'+copy+'/editable-copy',{method:'POST'})
      setCopy(null);open()
      await refresh('design')
    }catch(e){e.status===401?onLogout():setCopyError(e.message)}
    finally{setCopying(false)}
  }
  const projectWorkspace = {
    ...workspace,
    imports,
    designMode,
    designVisit: visit,
    reviewTarget,
    decision: route.decision,
    keepReview: route.keepReview,
    actor: user.id,
    actorLabel: user.local_preview ? '本机预览（未记录个人身份）' : '账号「' + user.username + '」',
    modelEnabled: !user.local_only,
    mergeAgent: !user.local_only && user.workspace_agents?.merge === true,
    onLogout,
    open,
    navigate: changeStep,
  }
  const loading=!header.projects||id&&!state&&!problem
  const actions=<div className="pj-actions">
    {basic&&batch&&!tool&&<DraftAccess workspace={projectWorkspace} viewing={viewing}
      onHistory={manual?()=>setDesignDialog('history'):null}
      onView={()=>setDraftId(viewing?null:revision.id)}/>}
    {basic&&stage===1&&!revision.reviewed_at&&<RevisionActions workspace={projectWorkspace} close={()=>open()}/>}
    {basic&&stage===1&&revision.reviewed_at&&<button className="button secondary small" title="在基础通式阶段另存可编辑的基础稿" onClick={askCopy}>另存可编辑基础稿</button>}
    {basic&&!tool&&revision&&step==='document'&&<button className="button secondary small" onClick={()=>open('approval')}>稿件审核</button>}
    {revision&&!basic&&!route.inHistory&&(stage!==2||layering||tool==='prior'&&revision.reviewed_at)&&<span className={revision.reviewed_with_differences?'v2-warn':'v2-meta'}>
      {stage===route.stage?'当前':'来源'}{draftNames[stage]}{revision.reviewed_at?' · '+reviewLabel(revision,state.version.job?.result):''}
    </span>}
    {route.stage===3&&tool==='prior'&&!route.inHistory&&<button className="button secondary small"
      onClick={()=>open('sources')}>选择来源稿</button>}
    {route.stage>1&&stage===route.stage&&!route.inHistory&&(stage!==2||layering)&&<>
      {tool!=='rules'&&<button className="button secondary small" onClick={()=>open('rules')}>通式与规则</button>}
      {tool!=='approval'&&<button className="button secondary small" onClick={()=>open('approval')}>稿件审核</button>}
    </>}
    {layering&&!selected&&['approval','history'].includes(tool)&&
      <button className="button secondary small" onClick={()=>open('opinions')}>审核意见</button>}
  </div>
  if(workspace.savedDrawing)return <>
    <WorkspaceHeader {...{header,user,route}} problem state={null} refresh={workspace.retryDrawing}/>
        <main className="v2-main" data-stage-one={(basic && !route.preparing) || undefined}>
      {children}
      <div role="alert" className="alert error">
        新版本已提交，无需重复保存。工作区刷新失败：{workspace.savedDrawing.readError}{' '}
        <button className="text-button" onClick={workspace.retryDrawing}>重新读取</button>
      </div>
    </main>
  </>
  const summary=batch&&<div className="v2-summary"><InputSummary batch={batch}/></div>
  return <>
    <WorkspaceHeader {...{header,user,state,route,open,onDelete,onLogout,manager,refresh,busy,problem}}
      onStage={next=>{setDraftId(null);route.switchStage(next)}}/>
      <main className="v2-main" data-stage-one={(basic && !route.preparing) || undefined}>
        {!loading && (
          <StageNavigation
            {...{ state, visited }}
            route={{ ...route, onManualCheck }}
            onStep={changeStep}
            onOpenApproval={route.openApproval}
          />
        )}
    {children}
    {loading&&!header.error&&<Busy>正在读取项目…</Busy>}
    {problem&&<div role="alert" className="alert error">{problem} <button className="text-button" onClick={()=>refresh()}>重新读取</button></div>}
    {!id&&!loading&&<ImportPanel onImport={onImport} busy={importing}/>}
    {state?.draft_scope_warning&&!route.inHistory&&<div role="status" className="alert warn">{state.draft_scope_warning}</div>}
    {!tool&&workspace.draftId&&!problem&&<Busy>正在计算首稿候选…</Busy>}
    {!tool&&batch&&!revision&&!state.project.head_id&&handoff?.draft_pending===true&&handoff.kind==='scaffolds'&&
      handoff.status==='done'&&handoff.target===batch.id&&<DraftHandoff key={handoff.id} workspace={projectWorkspace}/>}
    {state&&<div className="v2-frame">
      {viewing&&<SystemDraft workspace={projectWorkspace} onBack={()=>setDraftId(null)}/>}
      <div style={{display:viewing?'none':'contents'}}>
      {blocked?<div className="alert warn" role="status">{blocked}</div>:
        tool?<React.Suspense fallback={<Busy>正在打开项目工具…</Busy>}>
          <ProjectTools key={[tool,selected,filter,revision?.id].join('/')} workspace={projectWorkspace} group={route.group} phase={step} approvalTarget={route.approvalTarget} previewCache={previewCache} setProgress={route.setProgress}
            {...{primary,tool,selected,filter,tools,open,close,refs,setRefs,actions,evidenceEdits,onEvidenceSaved}}/>
        </React.Suspense>:
        !batch?<ImportPanel project={id} onImport={onImport} busy={importing}/>:
        step==='import'?<Inputs line={workspace.cursor?.line} batch={batch} navigate={changeStep} header={header}/>:
        step==='design'||step==='check'?<Bench key={batch.id} workspace={projectWorkspace} {...{tools,actions,summary,drawing,locked}}
          onImportFormula={()=>setDesignDialog('intake')}/>:<Review workspace={projectWorkspace} actions={actions}/>}
      </div>
            {batch && (
              <FormulaIntake
                key={JSON.stringify([user.id, id, batch.id])}
                {...{ drawing, locked }}
                library={imports}
                open={manual && designDialog === 'intake'}
                setOpen={(value) => setDesignDialog(value ? 'intake' : '')}
              />
            )}
      {manual&&designDialog==='history'&&<HistoryPicker workspace={projectWorkspace}
        onClose={()=>setDesignDialog('')} onUse={locked?null:g=>drawing.current.openFormula(g)}/>}
      {copy&&<Modal title="另存可编辑基础稿" onClose={()=>{if(!copying)setCopy(null)}} pending={copying}>
        <div className="dialog-form">
          <p>将复制当前基础稿的通式、取值和规则，保留已锁定的归属并重新核算。新建的待确认基础稿会成为全组当前稿。原稿和确认记录将保留。</p>
          {copyError&&<p role="alert" className="alert error">{copyError}</p>}
          <div className="modal-footer">
            <button className="button secondary" disabled={copying} onClick={()=>setCopy(null)}>取消</button>
            <button className="button primary" disabled={copying||copy!==revision?.id} onClick={fork}>确认另存基础稿</button>
          </div>
        </div>
      </Modal>}
    </div>}
    </main>
  </>
}

export default function DesignWorkspace({user,onLogout,...tools}) {
  const active=useWorkspaceGuard(user.id)
  const [projects,setProjects]=useState(null)
  const [project,setProject]=useState('')
  const [reload,setReload]=useState(0)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [notice,setNotice]=useState('')
  const [adding,setAdding]=useState(false)
  const storageKey='markushlab.project.'+user.id
  const choose=useCallback(id=>{
    setProject(id)
    setNotice('')
    setError('')
    try {sessionStorage.setItem(storageKey,JSON.stringify({project:id}))} catch {}
  },[storageKey])
  const load=useCallback(async()=>{
    try {
      const items=await api('/projects')
      setProjects(items)
      let stored
      try {
        const saved=sessionStorage.getItem(storageKey)
        stored=saved?.startsWith('{')?JSON.parse(saved).project:saved
      }catch{}
      choose(items.find(p=>p.id===stored)?.id||items[0]?.id||'')
    } catch(e) {if (e.status===401) onLogout(); else setError(e.message)}
  },[storageKey,choose,onLogout])
  useEffect(()=>{load()},[load])

  function onDelete(id) {
    const remaining=projects.filter(p=>p.id!==id)
    setProjects(remaining)
    choose(remaining[0]?.id||'')
    setNotice('项目已删除。')
  }
  async function create(name) {
    const {id}=await api('/projects',{method:'POST',body:{name}})
    setProjects(list=>[{id,name,owner:user.username},...list])
    choose(id)
    return id
  }
  async function act(task) {
    if(busy) return
    setBusy(true)
    setError('')
    try {await task()} catch(e) {if(e.status===401) onLogout(); else setError(e.message)}
    finally {setBusy(false)}
  }
  function onImport(file) {
    act(async()=>{
      if(!/\.(csv|xlsx)$/i.test(file.name)||file.size>5*1024*1024) throw new Error('请选择不超过 5 MB 的 .csv 或 .xlsx 文件。')
      const id=project||await create(file.name.replace(/\.[^.]+$/,'').slice(0,120).trim()||'新项目')
      if(!active())return
      const body=new FormData()
      body.append('file',file)
      const result=await api('/projects/'+id+'/imports?start=validate_only',{method:'POST',body})
      if(!result.batch_id||result.job_id!==null) throw new Error('未收到仅导入回执，请刷新项目后核对。')
      setReload(i=>i+1)
    })
  }
  const rememberAccess=useCallback((id,canManage)=>{
    setProjects(list=>list.map(item=>item.id===id?{...item,can_manage:canManage}:item))
  },[])
  const header={projects,project,choose,error,rememberAccess,locked:busy,
    adding:from=>setAdding(from==='retry'?'retry':true),
    logout:()=>act(async()=>{await api('/logout',{method:'POST'});onLogout()})}
  return <div className="v2">
    <Project key={project+':'+reload} id={project} importing={busy} {...{user,onImport,onLogout,onDelete,header,tools}}>
      {notice&&<div className="alert good" role="status"><span>{notice}</span><button className="text-button" onClick={()=>setNotice('')}>关闭</button></div>}
      {error&&!adding&&<div className="alert error" role="alert">{error} <button className="text-button" onClick={()=>{setReload(i=>i+1);load()}}>刷新项目</button></div>}
    </Project>
    {adding&&<Modal title="新建项目" onClose={()=>{setAdding(false);setError('')}} pending={busy}>
      <form className="dialog-form" onSubmit={e=>{
        e.preventDefault()
        const values=new FormData(e.currentTarget)
        const name=values.get('name').trim()
        if(!name){setError('请输入项目名称。');return}
        act(async()=>{await create(name);setAdding(false)})
      }}>
        {adding==='retry'&&<p>创建后请选择修正的清单。原项目、原批次及稿件都会保留。</p>}
        <label>项目名称 <input name="name" autoFocus required maxLength={120} onChange={()=>{if(error)setError('')}} disabled={busy} placeholder="输入项目名称"/></label>
        {error&&<p role="alert" className="alert error">{error}</p>}
        <div className="modal-footer">
          <button className="button secondary" type="button" disabled={busy} onClick={()=>{setAdding(false);setError('')}}>取消</button>
          <button className="button primary" disabled={busy}>创建项目</button>
        </div>
      </form>
    </Modal>}
  </div>
}

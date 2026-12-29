import DraftFindings from '../DraftFindings'
import { downloadWordFile } from '../../../services/wordDownload'
import {SavedFragments} from '../../substituents/review/SavedFragments'
import React, { useEffect, useRef, useState } from 'react'
import { Check, Download, FileText, History, Layers } from 'lucide-react'
import { api } from '../../../services/api'
import { Busy, Modal } from '../../../components/WorkbenchUi'
import RenameVariable from '../../substituents/review/RenameVariable'
import './writing.css'
import { draftKey, includedBlocks, isLayerSection, labels, scoped, stored, remember } from './writingOptions'
import { ChangeText, Navigator, ExportSettings, ScopeSummary } from './WritingControls'
import { Values, ScopeDesk, Paper } from './WritingPaper'

const reuseFor=120000

// Navigation can unmount both desks while one read is in flight. Share that
// read inside the mounted project, never a rejected promise or a stale draft.
function fetchManuscript(cache,stamp,path){
  const hit=cache.current
  if(hit?.stamp===stamp&&hit.pending)return hit.pending
  const entry={stamp}
  cache.current=entry
  entry.pending=api(path).then(data=>{
    if(cache.current===entry)cache.current={stamp,data,until:Date.now()+reuseFor}
    return data
  },error=>{
    if(cache.current===entry)cache.current=null
    throw error
  })
  return entry.pending
}

function EditorDesk({desk}){
  const {active,settings,setSettings}=desk
  return <div className="wd-layout">
    <Navigator desk={desk}/>
    <Paper desk={desk}/>
    <aside className="v2-panel wd-side">
      <div className="wd-tabs">
        <button aria-pressed={settings} onClick={()=>setSettings(true)}>导出设置</button>
        <button aria-pressed={!settings} disabled={!active} onClick={()=>setSettings(false)}>变量与来源</button>
      </div>
      {settings?<ExportSettings desk={desk}/>:active&&<>
        <Values key={active.key} desk={desk} column={active}/>
        {!desk.view.reviewed&&<button className="text-button" onClick={()=>desk.workspace.open('limits',null,1,active.group)}>修改允许组合</button>}
      </>}
    </aside>
  </div>
}

function WorkspaceContent({actions,workspace,path,view,setView,scopeView,inspect,running,setScopeGroup}){
  const {navigate}=workspace
  const key=draftKey(workspace)
  const refKey=key+'.cursor'
  const [target,setTarget]=useState(()=>stored(refKey,{}))
  const active=view.variables.find(c=>c.group===target.group&&c.slot===target.slot)||
    view.variables.find(c=>c.key===target.column)||view.variables[0]
  useEffect(()=>{setScopeGroup(scopeView?active?.group:null)},[scopeView,active?.group,setScopeGroup])
  const [dialog,setDialog]=useState(null)
  const [settings,setSettings]=useState(()=>!target.returning)
  useEffect(()=>{if(target.returning)remember(refKey,{...target,returning:false})},[refKey])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const selectionKey=key+'.'+view.revision
  const [format,setFormat]=useState(()=>view.word_available?stored(key+'.format','chemdraw'):'images')
  const [parts,setParts]=useState(()=>stored(selectionKey+'.parts',null))
  const [picks,setPicks]=useState(()=>stored(selectionKey+'.picks',null))
  useEffect(()=>{remember(selectionKey+'.picks',picks)},[selectionKey,picks])
  useEffect(()=>{remember(key+'.format',format)},[key,format])
  const variables=picks||view.variables.map(c=>c.key)
  const selected=view.variables.filter(c=>variables.includes(c.key))
  const variableName=c=>[Object.keys(view.engine.structures).length>1&&view.engine.structures[c.group]?.label,c.label].filter(Boolean).join(' · ')
  const canEdit=block=>!isLayerSection(block.section)||scopeView
  const available=section=>!isLayerSection(section)||workspace.state.layering_enabled||
    view.blocks.some(b=>b.section===section&&(b.manual||b.conflict))
  const choices=parts||[...new Set(['figures','definition',...view.blocks.filter(b=>b.manual).map(b=>b.section)])]
  /** @type {(keyof typeof labels)[]} */
  const sections = choices.filter(available)
  const oneValue=sections.length===1&&sections[0]==='actual'&&selected.length===1
  const manual=view.blocks.filter(b=>b.manual)
  const hasConditions=view.engine.body.some(b=>b.role==='intro'&&b.fragment_edit?.read_only)
  const exported=includedBlocks(view,sections,variables).filter(b=>b.manual)
  const hasEdits=exported.length>0
  const omitted=manual.length-exported.length
  const paper=useRef()
  const conflicts=view.blocks.filter(b=>b.conflict)
  function changeTarget(column,anchor){
    const next={column:column.key,group:column.group,slot:column.slot,anchor}
    setTarget(next);remember(refKey,next);setNotice('')
  }
  function locate(c,anchor=null){
    const block=view.blocks.find(b=>b.columns.includes(c.key)&&sections.includes(b.section))
    changeTarget(c,anchor||block?.key);setSettings(false)
  }
  useEffect(()=>{
    if(!target.anchor||scopeView||!paper.current)return
    const node=Array.from(paper.current.querySelectorAll('[data-block]')).find(n=>n.dataset.block===target.anchor)
    const dest=node||Array.from(paper.current.querySelectorAll('[data-block]')).find(n=>
      view.blocks.some(b=>b.key===n.dataset.block&&b.columns.includes(active?.key)))
    if(dest)paper.current.scrollTop+=dest.getBoundingClientRect().top-paper.current.getBoundingClientRect().top-65
  },[target.anchor,scopeView])
  function trace(c,line){
    const block=view.blocks.find(b=>b.columns.includes(c.key)&&sections.includes(b.section))
    remember(refKey,{column:c.key,group:c.group,slot:c.slot,anchor:target.anchor||block?.key||'actual:'+c.key,returning:true})
    remember(key+'.trace',{key:c.key,line,from:view.revision,step:scopeView?'scope':'document'})
    navigate({step:'check',line:line||null})
  }
  function selectSections(next){
    setParts(next);remember(selectionKey+'.parts',next)
    setNotice('');setError('')
  }
  async function save(action,body){
    workspace.manuscript.current=null
    const result=await api(path+action,{method:'POST',body:{digest:view.digest,...body}})
    if(!workspace.manuscript.current)workspace.manuscript.current={
      stamp:path+'#'+workspace.state.readSerial,data:result,until:Date.now()+reuseFor,
    }
    workspace.noteManuscript(result)
    setView(result)
    setNotice('文字已保存，结构和原始取值保持不变。')
    setError('')
    if(action==='/edit'&&body.action==='write'){
      const block=view.blocks.find(b=>b.key===body.key)
      if(block&&!sections.includes(block.section))selectSections([...sections,block.section])
    }
  }
  async function execute(task){
    if(busy)return
    setError('');setNotice('');setBusy(true)
    try{await task()}catch(e){setError(e.message)}finally{setBusy(false)}
  }
  /** @param {import('react').MouseEvent<HTMLAnchorElement>} e */
  function download(e) {
    e.preventDefault()
    execute(async () => {
      if (!sections.length) throw new Error('请先选择导出内容。')
      const withScope = sections.some((s) => scoped.has(s))
      if (view.variables.length && !variables.length && (withScope || sections.includes('audit')))
        throw new Error('请至少选择一个变量以生成取值索引。')
      const auditOnly = sections.length === 1 && sections[0] === 'audit'
      const mode = await downloadWordFile('/api' + path + '/word', {
        body: { digest: view.digest, sections, variables, editable: format === 'chemdraw' },
        signal: undefined,
        filename: () =>
          ((auditOnly || withScope) && selected.length === 1
            ? (view.engine.structures[selected[0].group].label + '-' + selected[0].label).replace(
                /[\\/:*?"<>|]/g,
                '_',
              ) + '-'
            : '') +
          (auditOnly ? '核对表-' : hasEdits ? '编辑稿-待核对-' : '通式及实施方案-待核对稿-') +
          view.revision.slice(0, 8) +
          '-文字' +
          view.serial +
          '.docx',
        failure: '未能生成文件，请重新核对选项。',
        missingFormat: '无法确认 Word 结构格式。',
      })
      const kind = auditOnly ? '核对表' : hasEdits ? '编辑稿' : '所选内容'
      setNotice(
        kind +
          '已导出 · ' +
          sections.map((k) => labels[k]).join('、') +
          (mode === 'chemdraw' ? ' · ChemDraw 对象请在桌面端验证编辑保存。' : ' · 结构图为图片。'),
      )
    })
  }
  const desk={workspace,canEdit,available,variableName,view,path,scopeView,hasEdits,active,busy,anchor:target.anchor,locate,trace,settings,setSettings,paper,format,setFormat,
    variables,selected,sections,selectSections,selectVariables:keys=>{setPicks(keys);setNotice('')},save,
    edit:(block,initial)=>setDialog({block,initial}),rename:column=>setDialog({column})}
  return <>
    <div className="v2-row wd-bar">
      <h2>{scopeView?<><Layers size={18}/>分层撰写 · 范围概括</>:<><FileText size={18}/>正文与导出</>}</h2>
      <div className="wd-controls">
        {actions}
        {view.history.length>1&&<button className="button secondary small" onClick={()=>setDialog({history:true})}><History size={14}/>文字历史</button>}
        {scopeView?<button className="button secondary small wd-inspect" onClick={()=>inspect.current?.showScope()}>组合范围</button>:<>
          <a className="button primary small" href="#export-document" aria-disabled={busy} onClick={download}>
            <Download size={15}/>{busy?'正在生成 Word…':oneValue?'导出 '+variableName(selected[0])+' 定义 Word':hasEdits?'导出编辑稿 Word':sections.length===1&&sections[0]==='audit'?'导出正文核对表 Word':'导出待核对稿 Word'}</a></>}
      </div>
    </div>
    {!scopeView&&workspace.state.version?.revision?.id===view.revision&&
      <DraftFindings report={workspace.state.version.stage1_draft?.local_review}/>}
    {scopeView&&<ScopeSummary view={view} batch={workspace.state.batch} running={running} openScope={()=>inspect.current?.showScope()}/>}
    {!scopeView&&<div className="v2-meta wd-selection" aria-label="本次导出范围">
      <strong>本次导出 {sections.some(s=>scoped.has(s)||s==='audit')&&view.variables.length>0&&
        (selected.length===1?variableName(selected[0])+' · ':selected.length+' / '+view.variables.length+' 个变量 · ')}
        {sections.map(k=>labels[k]).join('、')||'尚未选择内容'}</strong>
      <span>{format==='chemdraw'?'ChemDraw 对象':'图片版 Word'}{(hasEdits||oneValue&&!view.reviewed)&&' · 待核对'}</span>
      {!!view.variables.length&&<SavedFragments workspace={workspace} column={oneValue?selected[0]:active}/>}
      {oneValue&&active&&active!==selected[0]&&<button className="text-button v2-warn" onClick={()=>{setPicks([active.key]);setNotice('')}}>
        改为导出当前查看的 {variableName(active)}</button>}
      {hasConditions&&<span className={sections.includes('definition')?'':'v2-warn'}>
        {sections.includes('definition')?'含组合条件':'未选完整通式定义，组合条件不随本次导出'}
      </span>}
      {omitted>0?<strong className="v2-warn">不含已改的 {omitted} 段正文</strong>:
        hasEdits&&<span>含全部 {exported.length} 段人工修改</span>}
      {omitted>0&&<button className="text-button v2-warn" onClick={()=>{
        selectSections([...new Set([...sections,...manual.map(b=>b.section)])]);setPicks(null)
      }}>加入全部修改</button>}
    </div>}
    {error&&<p className="wd-alert" role="alert">{error}</p>}
    {notice&&<p className="wd-success" role="status"><Check size={14}/> {notice}</p>}
    {view.notes.map((note,i)=><p className="wd-alert" key={i}>{note}</p>)}
    {!view.check.text_audit.ok&&<p className="wd-alert">原稿仍存在图文核对问题。{view.check.text_audit.issues.join('，')}</p>}
    {conflicts.length>0&&<div className="wd-alert">{conflicts.length} 处人工文字与结构变更冲突。
      <button className="text-button" onClick={()=>desk.edit(conflicts[0])}>比较下一处</button></div>}
    {view.orphans.map(item=><div key={item.key} className="wd-alert">旧版人工段落已失去对应结构，保留在历史中。{item.text}
      <button className="text-button" onClick={()=>execute(()=>save('/edit',{key:item.key,action:'discard'}))}>确认仅留在历史中</button></div>)}
    {scopeView?<ScopeDesk desk={desk}/>:<EditorDesk desk={desk}/>}
    {dialog?.block&&!canEdit(dialog.block)&&<Modal title="范围定义" onClose={()=>setDialog(null)}>
      <div className="wd-form"><p>{dialog.block.text}</p>
        {dialog.block.conflict&&<><b>旧版人工文字</b><p>{dialog.block.conflict.text}</p>
          <button className="button secondary" disabled={busy||view.reviewed} onClick={()=>execute(async()=>{
            await save('/edit',{key:dialog.block.key,action:'reset'});setDialog(null)
          })}>采用系统原文</button></>}
        <small>范围定义在「分层撰写」中编辑。</small>
      </div>
    </Modal>}
    {dialog?.block&&canEdit(dialog.block)&&<ChangeText desk={desk} block={dialog.block} initial={dialog.initial} onClose={()=>setDialog(null)}/>}
    {dialog?.column&&<RenameVariable workspace={workspace} column={dialog.column}
      path={path.replace(/manuscript$/,'variables')} onClose={()=>setDialog(null)}/>}
    {dialog?.history&&<Modal title="文字历史" onClose={()=>setDialog(null)} pending={busy}><div className="wd-form">
      <p>仅恢复本结构版本的文字。当前文字也会留在记录中。</p>
      {view.history.map((item,i)=><div className="v2-row" key={item.serial}>
        <b>记录 {item.serial} · {new Date(item.created*1000).toLocaleString()}</b>
        {i===0?<small>当前</small>:<button className="text-button" disabled={busy} onClick={()=>execute(async()=>{
          await save('/history/'+item.serial,{});setDialog(null)
        })}>恢复此版文字</button>}
      </div>)}
    </div></Modal>}
  </>
}

export default function WritingDesk({workspace,actions,scopeView,inspect,running,setScopeGroup}){
  const path=workspace.root+'/revisions/'+workspace.state.version.revision.id+'/workspace/manuscript'
  const cache=workspace.manuscript
  const stamp=path+'#'+workspace.state.readSerial
  const [view,setView]=useState(()=>{
    const hit=cache.current
    return hit?.stamp===stamp&&hit.until>Date.now()?hit.data:null
  })
  const [error,setError]=useState('')
  useEffect(()=>{
    if(view)return
    let active=true
    fetchManuscript(cache,stamp,path).then(data=>{
      if(active){
        workspace.noteManuscript(data)
        setView(data)
      }
    }).catch(e=>{if(active)setError(e.message)})
    return ()=>{active=false}
  },[stamp,view])
  if(error)return <p role="alert">{error}</p>
  if(!view)return <Busy>正在核对实际取值与正文依据…</Busy>
  return <WorkspaceContent {...{actions,workspace,path,scopeView,view,setView,inspect,running,setScopeGroup}}/>
}

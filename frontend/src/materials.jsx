import React, { useEffect, useRef, useState } from 'react'
import { BookOpen, ExternalLink, FilePlus2, FileText, Pencil, Search, Upload } from 'lucide-react'
import { api, fileUrl, kindName, sectionName } from './api'
import { Badge, Empty, Field, Modal, Mol } from './common'

export function MaterialUpload({project,categories,onUploaded,label='上传 PDF',primary=false,disabled=false}) {
  const [open,setOpen]=useState(false)
  const [error,setError]=useState('')
  const [saving,setSaving]=useState(false)
  const [progress,setProgress]=useState('')
  const [skipped,setSkipped]=useState(0)
  const priorOnly=categories.length===1&&categories[0][0]==='prior'

  async function upload(event) {
    event.preventDefault()
    const {file,kind,publication,published}=event.currentTarget.elements
    const files=[...file.files]
    const metadata={kind:kind.value,publication:publication?.value,published:published?.value}
    setError('');setSaving(true);setSkipped(0)
    let last=null
    let duplicates=0
    try {
      if (!files.length) throw new Error('请选择 PDF 文件。')
      for (const [index,pdf] of files.entries()) {
        if (files.length>1) setProgress(`正在上传 ${index+1}/${files.length}：${pdf.name}`)
        const body=new FormData()
        const title=pdf.name.replace(/\.pdf$/i,'').trim()||'未命名 PDF'
        body.append('title',Array.from(title).slice(0,160).join(''))
        for (const [key,value] of Object.entries(metadata)) if (value) body.append(key,value)
        body.append('file',pdf)
        last=await api('/projects/'+project+'/documents',{method:'POST',body})
        if (last.duplicate) duplicates+=1
      }
      setOpen(false)
    } catch(error) {
      setError(error.message)
    } finally {
      setProgress('');setSkipped(duplicates)
      try {if(last) await onUploaded(last.document_id)}
      catch(error) {setError(error.message);setOpen(true)}
      finally {setSaving(false)}
    }
  }

  return <div className="material-upload">
    <button type="button" className={'button small '+(primary?'primary':'secondary')} disabled={disabled||saving}
      onClick={()=>{setError('');setOpen(true)}}><Upload size={16}/>{label}</button>
    {skipped>0&&<div className="alert warn" role="status">已跳过 {skipped} 份重复 PDF。
      <button type="button" className="text-button" onClick={()=>setSkipped(0)}>知道了</button></div>}
    {open&&<Modal title="上传申请材料" onClose={()=>{if (!saving) setOpen(false)}}>
      <form className="dialog-form" onSubmit={upload}>
        <Field label="材料类别"><select name="kind" autoFocus>{categories.map(([id,title])=><option key={id} value={id}>{title}</option>)}</select></Field>
        {priorOnly&&<div className="two-col"><Field label="公开号"><input name="publication"/></Field>
          <Field label="公开日"><input type="date" name="published"/></Field></div>}
        <Field label="PDF 文件"><input type="file" name="file" accept=".pdf,application/pdf" multiple required/></Field>
        <p className="muted">可一次选择多份 PDF，材料按文件名显示。缺文字的页面会排队进行本地 OCR。</p>
        {progress&&<div className="alert warn" role="status">{progress}</div>}
        {error&&<div className="alert error" role="alert">{error}</div>}
        <button className="button primary" disabled={saving}><Upload size={17}/>{saving?'上传中…':'上传并解析'}</button>
      </form>
    </Modal>}
  </div>
}

export default function Materials({ project,data,selectedRefs,setSelectedRefs,run,refresh,openEditor,reviewable,layering=false,automaticCase=false,priorOnly=false,showUpload=true }) {
  const root='/projects/'+project
  const [dialog,setDialog]=useState(null)
  const [rows,setRows]=useState([])
  const [docId,setDocId]=useState(null)
  const [q,setQ]=useState('')
  const [tag,setTag]=useState('')
  const [kind,setKind]=useState('')
  const [smiles,setSmiles]=useState('')
  const [error,setError]=useState('')
  const [formError,setFormError]=useState('')
  const [saving,setSaving]=useState(false)
  const [evidencePage,setEvidencePage]=useState(1)
  const [structureRequired,setStructureRequired]=useState(false)
  const request=useRef(0)
  const current=data.documents.find(item=>item.id===docId)
  const ocrPending=current?.ocr_status==='queued'||current?.ocr_status==='running'
  const aiOcrPending=current?.ai_ocr_status==='queued'||current?.ai_ocr_status==='running'
  const missingPages=current?.pages_without_text||[]
  const uncertainPages=current?.embedded_ocr_pages||[]
  const ocrError=current?.ocr_error
  const aiOcrError=current?.ai_ocr_error
  const canQueueOcr=current?.project_id===project&&!current.indexing&&!ocrPending&&
    (uncertainPages.length>0||missingPages.length>0&&
      (!current.ocr_status||current.ocr_status==='failed'||current.ocr_failed_page_count>0))
  const canQueueAiRead=Boolean(data.pdf_vision_available)&&current?.project_id===project&&
    current.status==='ready'&&!current.indexing&&!ocrPending&&!aiOcrPending
  const visible = category => priorOnly ? category==='prior' : !layering || category!=='prior'
  const categories=Object.entries(kindName).filter(([id])=>visible(id))
  const documents=data.documents.filter(doc=>visible(doc.kind))
  const ready=(current?[current]:documents).filter(item=>item.status==='ready')
    .map(item=>item.id+':'+item.indexing+':'+item.parser_version+':'+item.ocr_page_count+':'+(item.llm_ocr_page_count||0)+':'+(item.ai_ocr_status||'')).join('|')
  const displayedRows=rows.filter(row=>!row.kind||visible(row.kind))
  async function submit(action) {
    setFormError('');setSaving(true)
    try {await action()}
    catch(error) {setFormError(error.message)}
    finally {setSaving(false)}
  }
  function addEvidence(page=1, structure=false) {
    setFormError('');setEvidencePage(page);setStructureRequired(structure);setSmiles('');setDialog('evidence')
  }
  async function getRows(document,query=q,category=kind,tagFilter=tag) {
    const id=++request.current
    setError('')
    try {
      const found=await api(document?root+'/documents/'+document+'/evidence':
        root+'/evidence?'+new URLSearchParams({q:query,kind:priorOnly?'prior':category,tag:tagFilter}))
      if (id===request.current) setRows(found)
    } catch(error){if(id===request.current) setError(error.message)}
  }
  useEffect(()=>{getRows(docId)},[root,docId,ready])
  const select = row => {
    if (selectedRefs.some(ref=>ref.id===row.id)) setSelectedRefs(selectedRefs.filter(ref=>ref.id!==row.id))
    else {
      const doc=data.documents.find(item=>item.id===row.document_id)
      setSelectedRefs([...selectedRefs,{...row,kind:row.kind||doc?.kind,title:row.title||doc?.title}])
    }
  }
  return <div className="materials-grid">
    <section className="panel"><div className="panel-head"><div><h2>{priorOnly?'现有技术材料':layering?'专利案例':'申请材料'}</h2>
      <p>{priorOnly?'上传原件并核对公开号与公开日。':automaticCase?'查阅参考专利和本案依据。':
        layering?'上传参考案例并勾选要参考的条款。':'参考案例、现有技术与本案支持依据。'}</p></div>
      {showUpload&&<MaterialUpload {...{project,categories}} primary onUploaded={async document=>{
        setDocId(document);await refresh()
      }}/>}</div>
      {!documents.length?<Empty title="暂无申请材料" Icon={BookOpen}><p>上传 PDF 后可检索文字。缺文字的页面会排队进行本地 OCR。</p></Empty>:
        <div className="material-list">
          <button className={'list-link '+(!docId?'list-selected':'')} onClick={()=>setDocId(null)}><div><strong>全部材料</strong><small>检索已解析证据</small></div></button>
          {documents.map(doc=><button key={doc.id} className={'list-link '+(docId===doc.id?'list-selected':'')} onClick={()=>setDocId(doc.id)}>
            <div><strong>{doc.title}</strong><small>{kindName[doc.kind]}{doc.shared?' · 部门共享':''} · {doc.publication||doc.filename}</small>
            {doc.ocr_status==='queued'||doc.ocr_status==='running'?
              <small>{doc.ocr_status==='queued'?'本地 OCR 排队中':doc.ocr_progress}</small>:
              doc.ai_ocr_status==='queued'||doc.ai_ocr_status==='running'?
              <small>{doc.ai_ocr_status==='queued'?'AI 精读排队中':doc.ai_ocr_progress}</small>:
              (doc.ocr_page_count>0||doc.llm_ocr_page_count>0)&&<small>
                {doc.llm_ocr_page_count>0?`AI 精读 ${doc.llm_ocr_page_count} 页`:''}
                {doc.llm_ocr_page_count>0&&doc.ocr_page_count>0?' · ':''}
                {doc.ocr_page_count>0?`本地 OCR ${doc.ocr_page_count} 页`:''}
              </small>}
            {doc.status==='failed'&&<small className="field-error">{doc.message}</small>}</div>
            <Badge tone={doc.status==='ready'?'good':'warn'}>{doc.status==='ready'?doc.pages+' 页':doc.status==='failed'?'失败':'排队'}</Badge>
          </button>)}</div>}
    </section>
    <section className="panel"><div className="panel-head"><div><h2>{current?.title||'条款与实施例'}</h2>
      <p>{priorOnly?'由 IP 在原件对应页录入具体结构。':automaticCase?'生成后可以回查引用的原件。':
        '选中证据后，可关联到草稿或准备 AI 审核资料。'}</p></div>
      {!priorOnly&&(!automaticCase||selectedRefs.length>0)&&<Badge tone="good">已选 {selectedRefs.length}</Badge>}</div>
      {current?<><div className="panel-padding material-tools">
        <a className="button secondary small" target="_blank" rel="noreferrer" href={fileUrl(project,current.id)}><ExternalLink size={15}/>打开原件</a>
        {canQueueAiRead&&<button className="button secondary small" onClick={()=>run(async()=>{
          await api(root+'/documents/'+current.id+'/ai-read',{method:'POST',body:{}})
          await refresh()
        },'已提交 AI 精读关键页任务。')}>AI 精读关键页</button>}
        {priorOnly&&reviewable&&current.status==='ready'&&
          <button className="button secondary small" onClick={()=>addEvidence(1,true)}><FilePlus2 size={15}/>录入结构证据</button>}
        {current.status==='ready'&&current.project_id===project&&<details className="material-extra">
          <summary>更多材料操作</summary>
          <button className="button secondary small" onClick={()=>addEvidence()}><FilePlus2 size={15}/>录入证据</button>
          {reviewable&&current.kind==='case'&&<button className="button secondary small" onClick={()=>setDialog('share')}>{current.shared?'撤回共享':'发布到部门案例库'}</button>}
        </details>}
      </div>
      {current.status==='failed'&&<div className="alert error" role="alert">解析失败。{current.message} 可上传可读的 PDF 重试。</div>}
      {aiOcrPending&&<div className="panel-padding" role="status">
        {current.ai_ocr_status==='queued'?'AI 精读原页排队中…':current.ai_ocr_progress}
      </div>}
      {!aiOcrPending&&aiOcrError&&<div className="alert warn" role="status">{aiOcrError}</div>}
      {ocrPending&&<div className="panel-padding" role="status">
        {current.ocr_status==='queued'?'有 '+new Set([...missingPages,...uncertainPages]).size+' 页等待本地 OCR。':current.ocr_progress}
      </div>}
      {!ocrPending&&(missingPages.length>0||uncertainPages.length>0)&&<div className="alert warn scan-notice">
        <div><strong>{missingPages.length?'以下原件页缺少可检索文字':'以下原件页的文字层待核对'}</strong>
          {ocrError&&<p>{ocrError}</p>}
          <p>可直接打开原件页查看结构图或文字。{current.project_id===project?'需要时可补录证据。':'如需补录，请联系案例所属项目。'}</p>
          {canQueueOcr&&<button className="button secondary small" onClick={()=>run(async()=>{
            await api(root+'/documents/'+current.id+'/ocr',{method:'POST'})
            await refresh()
          })}>{current.ocr_status?'重试本地 OCR':'对缺文字页补做 OCR'}</button>}
          <MissingPages {...{pages:[...new Set([...missingPages,...uncertainPages])].sort((a,b)=>a-b),project,document:current,addEvidence}}/>
        </div>
      </div>}</>:<form className="search-form panel-padding" onSubmit={e=>{e.preventDefault();getRows(null)}}>
        <div className="search-input"><Search size={17}/><input aria-label="检索条款" value={q} onChange={e=>setQ(e.target.value)} placeholder="搜索条款、实施例或关键词"/></div>
        <select aria-label="材料类别" value={kind} onChange={e=>setKind(e.target.value)}><option value="">全部类别</option>
          {categories.map(([id,label])=><option value={id} key={id}>{label}</option>)}</select>
        <input aria-label="结构标签" value={tag} onChange={e=>setTag(e.target.value)} placeholder="结构标签"/>
        <button className="button secondary small">检索</button>
      </form>}
      {error&&<div className="alert error">{error}</div>}
      {!priorOnly&&selectedRefs.length>0&&<div className="panel-padding chips selection-strip">{selectedRefs.map(row=><button key={row.id} className="chip selected" onClick={()=>select(row)}>{row.label} ×</button>)}</div>}
      {displayedRows.length===0?<Empty title="暂无可展示的证据" Icon={FileText}><p>图式或无文字页可从原件手工录入。</p></Empty>:
        <div className="evidence-list">{displayedRows.map(row=><article key={row.id} className="evidence-item">
          <div className="form-strip">{priorOnly?<strong>{row.label}</strong>:<label className="check-inline"><input type="checkbox" checked={selectedRefs.some(ref=>ref.id===row.id)}
            onChange={()=>select(row)}/><strong>{row.label}</strong></label>}
            <Badge>{sectionName[row.section]||row.section}</Badge>
            {row.text_source==='llm_ocr'&&<Badge tone="good">AI 原页精读，可回查原件</Badge>}
            {row.text_source==='ocr'&&<Badge tone="warn">OCR 摘录，需回查原件</Badge>}
            {row.text_source==='embedded_ocr'&&<Badge tone="warn">原件隐藏文字层，需回查原件</Badge>}
            {canQueueAiRead&&current&&row.document_id===current.id&&row.text_source!=='manual'&&
              <button type="button" className="text-button" onClick={()=>run(async()=>{
                await api(root+'/documents/'+current.id+'/ai-read',{method:'POST',body:{pages:[row.page]}})
                await refresh()
              },`已提交第 ${row.page} 页 AI 精读。`)}>AI 重读此页</button>}
            <span>{row.title||current?.title}</span>
            <a target="_blank" rel="noreferrer" href={fileUrl(project,row.document_id,row.page)}>原件第 {row.page} 页 <ExternalLink size={13}/></a></div>
          <p>{row.excerpt}</p>
          {!!row.guidance?.length&&<div className="case-guidance"><strong>IP 通用指导</strong>
            {row.guidance.map(note=><p key={note.id}>{note.text}</p>)}
          </div>}{row.smiles&&<div className="evidence-mol"><Mol compact smiles={row.smiles}/><code>{row.smiles}</code></div>}
        </article>)}</div>}
    </section>
    {dialog==='share'&&current&&<Modal title={current.shared?'撤回共享案例':'发布到部门案例库'} onClose={()=>setDialog(null)}>
      <div className="dialog-form"><p>{current.shared?'撤回后，其他项目只能看到历史引用标记。':'发布后，部门工作台账号可以查看此案例的原件与证据。请核对发布范围。'}</p>
      <button className="button primary" onClick={()=>run(async()=>{await api(root+'/documents/'+current.id+'/share?shared='+!current.shared,{method:'PUT'});setDialog(null);await refresh()},'部门案例库已更新。')}>{current.shared?'撤回':'发布案例'}</button></div></Modal>}
    {dialog==='evidence'&&current&&<Modal title="录入原件证据" onClose={()=>setDialog(null)}><form className="dialog-form" onSubmit={event=>{
      event.preventDefault();const values=Object.fromEntries(new FormData(event.currentTarget))
      const body={...values,page:Number(values.page),smiles:smiles.trim()||null}
      submit(async()=>{await api(root+'/documents/'+docId+'/evidence',{method:'POST',body})
        setDialog(null);await getRows(docId)})
    }}>
      <div className="two-col"><Field label="原件页码"><input type="number" name="page" min="1" max={current.pages} defaultValue={evidencePage} required/></Field>
      <Field label="类型"><select name="section" defaultValue={structureRequired||evidencePage>1?'figure':'claim'}>
        {Object.entries(sectionName).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></Field></div>
      <Field label="条款、实施例或图号"><input name="label" required/></Field>
      <Field label="摘录或图式说明"><textarea name="excerpt" rows={4} required/></Field>
      <Field label="已确认的具体结构 SMILES"><div className="input-action"><input aria-label="已确认的具体结构 SMILES" required={structureRequired}
        value={smiles} onChange={e=>setSmiles(e.target.value)} placeholder={structureRequired?'填写或绘制具体结构':'可选'}/>
        <button className="button secondary small" type="button" onClick={()=>openEditor(smiles,setSmiles)}><Pencil size={15}/>绘制</button></div></Field>
      {formError&&<div className="alert error" role="alert">{formError}</div>}
      <button className="button primary" disabled={saving}>保存证据</button>
    </form></Modal>}
  </div>
}

function MissingPages({pages,project,document,addEvidence}) {
  const links=(items)=>items.map(page=><span key={page} className="scan-page">
    <a target="_blank" rel="noreferrer" href={fileUrl(project,document.id,page)}>原件第 {page} 页</a>
    {document.project_id===project&&<button className="text-button" onClick={()=>addEvidence(page)}>补录第 {page} 页</button>}
  </span>)
  return <div>
    {links(pages.slice(0,8))}
    {pages.length>8&&<details><summary>查看其余 {pages.length-8} 页</summary>{links(pages.slice(8))}</details>}
  </div>
}


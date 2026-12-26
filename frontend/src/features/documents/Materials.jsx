import React, { useEffect, useState } from 'react'
import { BookOpen, ExternalLink, FilePlus2, FileText, Pencil, Search, Upload } from 'lucide-react'
import { api, fileUrl, kindName, sectionName } from '../../services/api'
import { Badge, Busy, Empty, Field, Modal, Mol } from '../../components/WorkbenchUi'
import { useWorkspaceGuard } from '../../components/useWorkspaceGuard'

function cleanProgress(text) {
  if (!text) return ''
  return text
    .replace(/^AI 精读原页\s*/, 'AI 识别 ')
    .replace(/^AI 精读关键页\s*/, 'AI 识别 ')
    .replace(/^优先识别权利要求页\s*/, '识别权利要求 ')
    .replace(/^本地 OCR\s*/, '识别 ')
    .replace(/^Tesseract OCR\s*/, '识别 ')
    .trim()
}

export function documentStatus(doc) {
  if (!doc) return { state: 'idle', busy: false, tone: '', badge: '', detail: '' }
  if (doc.status === 'failed') {
    return { state: 'failed', busy: false, tone: 'error', badge: '解析失败', detail: doc.message || '请检查 PDF 后重新上传' }
  }
  if (doc.status === 'queued') {
    return { state: 'queued', busy: true, tone: 'muted', badge: '等待解析', detail: '正在排队读取文档…' }
  }
  if (doc.indexing) {
    return { state: 'parsing', busy: true, tone: 'warn', badge: '正在解析', detail: '正在读取文字与条款结构…' }
  }
  if (doc.ocr_status === 'running') {
    const step = cleanProgress(doc.ocr_progress)
    return {
      state: 'ocr_running', busy: true, tone: 'warn',
      badge: step ? `识别中 · ${step}` : '正在识别',
      detail: step ? `正在识别扫描页（${step}）` : '正在识别扫描页与关键权利要求…',
    }
  }
  if (doc.ocr_status === 'queued') {
    const pages = doc.pages ? `（共 ${doc.pages} 页）` : ''
    return {
      state: 'ocr_queued', busy: true, tone: 'muted',
      badge: '排队识别中',
      detail: `前面还有文件正在处理，稍后自动开始识别${pages}`,
    }
  }
  if (doc.ai_ocr_status === 'running') {
    const step = cleanProgress(doc.ai_ocr_progress)
    return {
      state: 'ai_running', busy: true, tone: 'warn',
      badge: step ? `精读中 · ${step}` : 'AI 精读中',
      detail: step ? `正在由 AI 精读关键页（${step}）` : '正在由 AI 精读关键页…',
    }
  }
  if (doc.ai_ocr_status === 'queued') {
    return { state: 'ai_queued', busy: true, tone: 'muted', badge: '排队精读中', detail: '排队等待 AI 精读关键页…' }
  }
  const summary = []
  if (doc.pages) summary.push(`${doc.pages} 页`)
  if (doc.llm_ocr_page_count > 0) summary.push(`AI 精读 ${doc.llm_ocr_page_count} 页`)
  else if (doc.ocr_page_count > 0) summary.push(`扫描识别 ${doc.ocr_page_count} 页`)
  return { state: 'ready', busy: false, tone: 'good', badge: '已就绪', detail: summary.join(' · ') }
}

export function MaterialUpload({project,categories,onUploaded,label='上传 PDF',primary=false,disabled=false}) {
  const active=useWorkspaceGuard(project)
  const [open,setOpen]=useState(false)
  const [error,setError]=useState('')
  const [saving,setSaving]=useState(false)
  const [progress,setProgress]=useState('')
  const [skipped,setSkipped]=useState(0)
  const singleCategory=categories.length===1
  const priorOnly=singleCategory&&categories[0][0]==='prior'
  const modalTitle=priorOnly?'上传现有技术 PDF':(singleCategory&&categories[0][0]==='case'?'上传参考专利 PDF':'上传申请材料')

  async function upload(event) {
    event.preventDefault()
    const {file,kind,publication,published,allow_external}=event.currentTarget.elements
    const files=[...file.files]
    const metadata={kind:kind.value,allow_external:allow_external.checked,publication:publication?.value,published:published?.value}
    setError('');setSaving(true);setSkipped(0)
    let first=null
    let duplicates=0
    try {
      if (!files.length) throw new Error('请选择 PDF 文件。')
      for (const [index,pdf] of files.entries()) {
        if (!active()) return
        if (files.length>1) setProgress(`正在上传 ${index+1}/${files.length}：${pdf.name}`)
        const body=new FormData()
        const title=pdf.name.replace(/\.pdf$/i,'').trim()||'未命名 PDF'
        body.append('title',Array.from(title).slice(0,160).join(''))
        for (const [key,value] of Object.entries(metadata)) if (value) body.append(key,value)
        body.append('file',pdf)
        const uploaded=await api('/projects/'+project+'/documents',{method:'POST',body})
        if (!first) first=uploaded
        if (uploaded.duplicate) duplicates+=1
      }
      setOpen(false)
    } catch(error) {
      setError(error.message)
    } finally {
      setProgress('');setSkipped(duplicates)
      try {if(first&&active()) await onUploaded(first.document_id)}
      catch(error) {setError(error.message);setOpen(true)}
      finally {setSaving(false)}
    }
  }

  return <div className="material-upload">
    <button type="button" className={'button small '+(primary?'primary':'secondary')} disabled={disabled||saving}
      onClick={()=>{setError('');setOpen(true)}}><Upload size={16}/>{label}</button>
    {skipped>0&&<div className="alert warn" role="status">已跳过 {skipped} 份重复 PDF。
      <button type="button" className="text-button" onClick={()=>setSkipped(0)}>知道了</button></div>}
    {open&&<Modal title={modalTitle} onClose={()=>{if (!saving) setOpen(false)}}>
      <form className="dialog-form" onSubmit={upload}>
        {singleCategory?<input type="hidden" name="kind" value={categories[0][0]}/>:
          <Field label="材料类别"><select name="kind" autoFocus>{categories.map(([id,title])=><option key={id} value={id}>{title}</option>)}</select></Field>}
        {priorOnly&&<div className="two-col"><Field label="公开号"><input name="publication"/></Field>
          <Field label="公开日"><input type="date" name="published"/></Field></div>}
        <Field label="PDF 文件"><input type="file" name="file" accept=".pdf,application/pdf" multiple required autoFocus={singleCategory}/></Field>
        <p className="muted">支持多份 PDF。默认仅在本机解析文字和扫描页。</p>
        <label><input name="allow_external" type="checkbox" disabled={saving}/> 我已获授权，同意将本次所选文件的部分原页图像（含文字、结构与编号）发送至外部 WorkBuddy 视觉模型精读。</label>
        {progress&&<div className="alert warn" role="status">{progress}</div>}
        {error&&<div className="alert error" role="alert">{error}</div>}
        <button className="button primary" disabled={saving}><Upload size={17}/>{saving?'上传中…':'上传并解析'}</button>
      </form>
    </Modal>}
  </div>
}

export default function Materials({ project,data,selectedRefs,setSelectedRefs,run,refresh,openEditor,layering=false,automaticCase=false,priorOnly=false,showUpload=true,focusedDoc=null,selection=null,onEvidenceSaved }) {
  const root='/projects/'+project
  const [dialog,setDialog]=useState(null)
  const [reading,setReading]=useState(null)
  const [docId,setDocId]=useState(focusedDoc?.id||null)
  const [sectionFilter,setSectionFilter]=useState('all')
  const [q,setQ]=useState('')
  const [query,setQuery]=useState('')
  const [reload,setReload]=useState(0)
  const [edits,setEdits]=useState({})

  useEffect(()=>{
    if (focusedDoc?.id) {
      setDocId(focusedDoc.id)
      setSectionFilter('all')
      setDialog(null)
      setReload(value=>value+1)
    }
  },[focusedDoc?.id,focusedDoc?.seq])

  const current=data.documents.find(item=>item.id===docId)
  const canSupplement=current?.project_id===project&&(!current.shared||data.project.can_manage===true)
  const evidenceForm=canSupplement&&dialog?.project===project&&dialog?.document===current?.id?dialog:null
  const currentStatus=documentStatus(current)
  const ocrPending=current?.ocr_status==='queued'||current?.ocr_status==='running'
  const aiOcrPending=current?.ai_ocr_status==='queued'||current?.ai_ocr_status==='running'
  const isDocProcessing=Boolean(current&&currentStatus.busy)
  const missingPages=current?.pages_without_text||[]
  const uncertainPages=current?.embedded_ocr_pages||[]
  const unparsedPages=[...new Set([...missingPages,...uncertainPages])].sort((a,b)=>a-b)
  const ocrError=current?.ocr_error
  const aiOcrError=current?.ai_ocr_error
  const canQueueOcr=current?.project_id===project&&!current.indexing&&!ocrPending&&
    (uncertainPages.length>0||missingPages.length>0&&
      (!current.ocr_status||current.ocr_status==='failed'||current.ocr_failed_page_count>0))
  const visible = category => priorOnly ? category==='prior' : !layering || category!=='prior'
  const categories=Object.entries(kindName).filter(([id])=>visible(id))
  const documents=data.documents.filter(doc=>visible(doc.kind))
  const ready=(current?[current]:documents).filter(item=>item.status==='ready')
    .map(item=>item.id+':'+item.indexing+':'+item.parser_version+':'+item.ocr_page_count+':'+(item.llm_ocr_page_count||0)+':'+(item.ocr_status||'')+':'+(item.ai_ocr_status||'')).join('|')
  const evidenceUrl=docId?root+'/documents/'+docId+'/evidence':
    root+'/evidence?'+new URLSearchParams({q:query,kind:priorOnly?'prior':''})
  const readKey=JSON.stringify([evidenceUrl,ready,reload,edits[evidenceUrl]||0])
  const activeRead=reading?.key===readKey?reading:null
  const error=activeRead?.error
  const loading=!activeRead
  const displayedRows=(activeRead?.rows||[]).filter(row=>
    (!docId||row.document_id===docId)&&(!row.kind||visible(row.kind)))
  const contentRows=displayedRows.filter(row=>row.text_source!=='page_image')
  const sectionCounts={
    claim: contentRows.filter(row=>row.section==='claim').length,
    description: contentRows.filter(row=>row.section==='description').length,
    example: contentRows.filter(row=>row.section==='example').length,
    figure: contentRows.filter(row=>row.section==='figure').length,
  }
  const filteredRows=current&&sectionFilter!=='all'
    ? contentRows.filter(row=>row.section===sectionFilter)
    : contentRows
  const showProcessingPlaceholder=Boolean(current&&isDocProcessing&&contentRows.length===0)

  function addEvidence(page=1, structure=false) {
    setDialog({token:Symbol(),project,document:docId,page,structure,smiles:'',saving:false,error:''})
  }
  function updateEvidence(token, changes) {
    setDialog(form=>form?.token===token?{...form,...changes}:form)
  }
  async function saveEvidence(event) {
    event.preventDefault()
    const {token,document,smiles}=evidenceForm
    const values=Object.fromEntries(new FormData(event.currentTarget))
    const body={...values,page:Number(values.page),smiles:smiles.trim()||null}
    const url=root+'/documents/'+document+'/evidence'
    updateEvidence(token,{saving:true,error:''})
    try {
      await api(url,{method:'POST',body})
      onEvidenceSaved?.(document)
      setEdits(previous=>({...previous,[url]:(previous[url]||0)+1}))
      setDialog(form=>form?.token===token?null:form)
    } catch(error) {
      updateEvidence(token,{saving:false,error:error.message})
    }
  }
  useEffect(()=>{
    let active=true
    api(evidenceUrl).then(rows=>{
      if(active) setReading({key:readKey,rows})
    }).catch(error=>{
      if(active) setReading({key:readKey,error:error.message})
    })
    return ()=>{active=false}
  },[evidenceUrl,readKey])
  const select = row => {
    if (selectedRefs.some(ref=>ref.id===row.id)) setSelectedRefs(selectedRefs.filter(ref=>ref.id!==row.id))
    else {
      const doc=data.documents.find(item=>item.id===row.document_id)
      setSelectedRefs([...selectedRefs,{...row,kind:row.kind||doc?.kind,title:row.title||doc?.title}])
    }
  }
  const switchDocument = id => {
    if(id!==docId) {
      setDialog(null)
      setReload(value=>value+1)
    }
    setDocId(id)
    setSectionFilter('all')
    if(!id) setQuery(q)
  }
  return <div className="materials-grid">
    <section className="panel"><div className="panel-head"><div><h2>{priorOnly?'现有技术材料':layering?'专利案例':'申请材料'}</h2>
      {priorOnly&&<p>请核对公开号与公开日。</p>}</div>
      {showUpload&&<MaterialUpload {...{project,categories}} primary onUploaded={async document=>{
        switchDocument(document);await refresh()
      }}/>}</div>
      {!documents.length?(showUpload&&<Empty title="暂无申请材料" Icon={BookOpen}/>):
        <div className="material-list">
          <button className={'list-link '+(!docId?'list-selected':'')} onClick={()=>switchDocument(null)}>
            <div><strong>全部材料</strong><small>跨文件检索已解析条款</small></div>
          </button>
          {documents.map((doc,index)=>{
            const info=documentStatus(doc)
            const entry=<button key={doc.id} className={'list-link '+(docId===doc.id?(selection?'st-previewing':'list-selected'):'')} onClick={()=>switchDocument(doc.id)}>
              <div className="material-item-main">
                <span className="material-title-row"><span className="doc-index">{index+1}.</span><strong>{doc.title}</strong>{selection&&docId===doc.id&&<small>预览中</small>}</span>
                <small>{kindName[doc.kind]}{selection&&[doc.publication,doc.published].filter(Boolean).map(item=>' · '+item)}{doc.shared?' · 部门共享':''}{info.detail&&info.detail!==doc.pages+' 页'?` · ${info.detail}`:''}</small>
              </div>
              <Badge tone={info.tone}>{info.state==='ready'&&doc.pages?`${doc.pages} 页`:info.badge}</Badge>
            </button>
            if(!selection)return entry
            return <div key={doc.id} className="st-choice">
              <input type="checkbox" aria-label={'纳入对照 '+doc.title} checked={selection.ids.includes(doc.id)}
                disabled={selection.busy||doc.status!=='ready'} onChange={e=>selection.toggle(doc.id,e.target.checked)}/>
              {entry}
            </div>
          })}
        </div>}
    </section>
    <section className="panel"><div className="panel-head"><div><h2>{current?.title||'条款与实施例'}</h2>
      <p>{current?(isDocProcessing?currentStatus.detail:
        current.status==='failed'?'该文件解析失败，请检查 PDF 原件。':
        loading?'正在读取条款…':error?'条款读取失败。':
        `共提取 ${contentRows.length} 条可读内容${sectionCounts.claim?`（含 ${sectionCounts.claim} 条权利要求）`:''}`):
        priorOnly?'请对照原件页录入已核实的具体结构。':automaticCase?'选择专利或搜索条款。':
        '选中证据后，可关联到草稿或准备 AI 审核资料。'}</p></div>
      {!priorOnly&&selectedRefs.length>0&&<Badge tone="good">已选 {selectedRefs.length}</Badge>}</div>
      {current?<>
        {!showProcessingPlaceholder&&<div className="panel-padding material-tools">
          <a className="button secondary small" target="_blank" rel="noreferrer" href={fileUrl(project,current.id)}><ExternalLink size={15}/>打开原件</a>
          {priorOnly&&canSupplement&&current.status==='ready'&&
            <button className="button secondary small" onClick={()=>addEvidence(1,true)}><FilePlus2 size={15}/>录入结构证据</button>}
        </div>}
        {current.status==='failed'&&<div className="alert error" role="alert">解析失败。{current.message} 可上传可读的 PDF 重试。</div>}
        {showProcessingPlaceholder?<div className="material-processing-card" role="status">
          <Busy>{currentStatus.badge}</Busy>
          <p>{currentStatus.detail}</p>
          <small className="muted">系统按左侧列表顺序从上到下依次解析，优先识别权利要求页，完成后自动显示正文。</small>
          {current.status==='ready'&&<a className="button secondary small" target="_blank" rel="noreferrer" href={fileUrl(project,current.id)}>
            <ExternalLink size={15}/>先预览原件 PDF</a>}
        </div>:<>
          {isDocProcessing&&<div className="material-inline-progress" role="status">
            <Busy>{currentStatus.detail}</Busy>
            <span className="muted">下方已可先查看已提取的正文。</span>
          </div>}
          {data.pdf_vision_available&&!isDocProcessing&&current.status==='ready'&&current.project_id===project&&
            <details key={current.id}><summary>授权外部模型精读指定原页</summary>
              <form className="dialog-form" onSubmit={e=>{
                e.preventDefault()
                const form=e.currentTarget
                const page=Number(form.elements.page.value)
                const id=current.id
                form.reset()
                run(async()=>{
                  await api(root+'/documents/'+id+'/ai-read',{method:'POST',body:{pages:[page],allow_external:true}})
                  await refresh()
                })
              }}>
                <label>原件页码<input type="number" name="page" min="1" max={current.pages} required/></label>
                <label><input type="checkbox" required/>我已获授权，同意将本页完整图像发送至外部 WorkBuddy 视觉模型。</label>
                <button type="submit" className="button secondary small">发送所选页</button>
              </form></details>}
          {!aiOcrPending&&aiOcrError&&<div className="alert warn" role="status">{aiOcrError}</div>}
          {!isDocProcessing&&unparsedPages.length>0&&unparsedPages.length<=3&&
            <div className="alert warn scan-notice">
              <div><strong>{missingPages.length?'以下原件页缺少可检索文字':'以下原件页的文字层待核对'}</strong>
                {ocrError&&<p>{ocrError}</p>}
                <p>可直接打开原件页查看结构图或文字。{canSupplement?'需要时可补录证据。':'如需补录，请联系案例所属项目负责人。'}</p>
                {canQueueOcr&&<button className="button secondary small" onClick={()=>run(async()=>{
                  await api(root+'/documents/'+current.id+'/ocr',{method:'POST'})
                  await refresh()
                })}>{current.ocr_status?'重新识别扫描页':'识别缺文字页'}</button>}
                <MissingPages pages={unparsedPages} project={project} document={current} addEvidence={canSupplement?addEvidence:null}/>
              </div>
            </div>}
        </>}
      </> : <form className="search-form panel-padding" onSubmit={e=>{
        e.preventDefault();setQuery(q);setReload(value=>value+1)
      }}>
        <div className="search-input"><Search size={17}/><input aria-label="检索条款" value={q} onChange={e=>setQ(e.target.value)} placeholder="搜索条款、实施例或关键词"/></div>
        <button className="button secondary small">检索</button>
      </form>}
      {error&&<div className="alert error" role="alert">{error}
        <button className="button secondary small" onClick={()=>setReload(value=>value+1)}>重试读取</button>
      </div>}
      {!priorOnly&&selectedRefs.length>0&&<div className="panel-padding chips selection-strip">{selectedRefs.map(row=><button key={row.id} className="chip selected" title={row.title} onClick={()=>select(row)}>{row.title||kindName[row.kind]} · {row.label} ×</button>)}</div>}
      {!showProcessingPlaceholder&&current&&contentRows.length>0&&<div className="material-section-tabs" role="tablist" aria-label="按章节筛选">
        <button type="button" className={'chip '+(sectionFilter==='all'?'selected':'')} onClick={()=>setSectionFilter('all')}>全部 ({contentRows.length})</button>
        {sectionCounts.claim>0&&<button type="button" className={'chip '+(sectionFilter==='claim'?'selected':'')} onClick={()=>setSectionFilter('claim')}>权利要求 ({sectionCounts.claim})</button>}
        {sectionCounts.description>0&&<button type="button" className={'chip '+(sectionFilter==='description'?'selected':'')} onClick={()=>setSectionFilter('description')}>说明书 ({sectionCounts.description})</button>}
        {sectionCounts.example>0&&<button type="button" className={'chip '+(sectionFilter==='example'?'selected':'')} onClick={()=>setSectionFilter('example')}>实施例 ({sectionCounts.example})</button>}
        {sectionCounts.figure>0&&<button type="button" className={'chip '+(sectionFilter==='figure'?'selected':'')} onClick={()=>setSectionFilter('figure')}>附图 ({sectionCounts.figure})</button>}
      </div>}
      {documents.length>0&&!loading&&!error&&!showProcessingPlaceholder&&(filteredRows.length===0?<Empty title={current?'暂未提取到可读文字':'暂无可展示的条款'} Icon={FileText}><p>{current?'可点击上方「打开原件」查看原件页面。':'请调整搜索条件，或检查材料解析状态。'}</p></Empty>:
        <div className="evidence-list">{filteredRows.map(row=><article key={row.id} className="evidence-item">
          <div className="form-strip">{priorOnly?<strong>{row.label}</strong>:<label className="check-inline"><input type="checkbox" checked={selectedRefs.some(ref=>ref.id===row.id)}
            onChange={()=>select(row)}/><strong>{row.label}</strong></label>}
            <Badge>{sectionName[row.section]||row.section}</Badge>
            {row.text_source==='llm_ocr'&&<Badge tone="good" title="AI 视觉精读原页，可点击右侧对照原件">AI 精读</Badge>}
            {row.text_source==='ocr'&&<Badge tone="warn" title="扫描识别摘录，建议对照原件核对">扫描识别</Badge>}
            {row.text_source==='embedded_ocr'&&<Badge tone="warn" title="来自原件内嵌文字层，建议对照原件核对">原件文字层</Badge>}
            {!current&&<span className="muted">{row.title}</span>}
            <a target="_blank" rel="noreferrer" href={fileUrl(project,row.document_id,row.page)}>原件第 {row.page} 页 <ExternalLink size={13}/></a></div>
          <p>{row.excerpt}</p>
          {!!row.guidance?.length&&<div className="case-guidance"><strong>部门通用指导</strong>
            {row.guidance.map(note=><p key={note.id}>{note.text}</p>)}
          </div>}{row.smiles&&<div className="evidence-mol"><Mol compact smiles={row.smiles}/><code>{row.smiles}</code></div>}
        </article>)}</div>)}
    </section>
    {evidenceForm&&<Modal title="录入原件证据" onClose={()=>setDialog(null)}><form className="dialog-form" onSubmit={saveEvidence}>
      <div className="two-col"><Field label="原件页码"><input type="number" name="page" min="1" max={current.pages} defaultValue={evidenceForm.page} required/></Field>
      <Field label="类型"><select name="section" defaultValue={evidenceForm.structure||evidenceForm.page>1?'figure':'claim'}>
        {Object.entries(sectionName).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></Field></div>
      <Field label="条款、实施例或图号"><input name="label" required/></Field>
      <Field label="摘录或图式说明"><textarea name="excerpt" rows={4} required/></Field>
      <Field label="已确认的具体结构 SMILES"><div className="input-action"><input aria-label="已确认的具体结构 SMILES" required={evidenceForm.structure}
        value={evidenceForm.smiles} onChange={e=>updateEvidence(evidenceForm.token,{smiles:e.target.value})} placeholder={evidenceForm.structure?'填写或绘制具体结构':'可选'}/>
        <button className="button secondary small" type="button" onClick={()=>
          openEditor(evidenceForm.smiles,smiles=>updateEvidence(evidenceForm.token,{smiles}))}><Pencil size={15}/>绘制</button></div></Field>
      {evidenceForm.error&&<div className="alert error" role="alert">{evidenceForm.error}</div>}
      <button className="button primary" disabled={evidenceForm.saving}>保存证据</button>
    </form></Modal>}
  </div>
}

function MissingPages({pages,project,document,addEvidence}) {
  const links=(items)=>items.map(page=><span key={page} className="scan-page">
    <a target="_blank" rel="noreferrer" href={fileUrl(project,document.id,page)}>原件第 {page} 页</a>
    {addEvidence&&document.project_id===project&&<button className="text-button" onClick={()=>addEvidence(page)}>补录第 {page} 页</button>}
  </span>)
  return <div>
    {links(pages.slice(0,8))}
    {pages.length>8&&<details><summary>查看其余 {pages.length-8} 页</summary>{links(pages.slice(8))}</details>}
  </div>
}

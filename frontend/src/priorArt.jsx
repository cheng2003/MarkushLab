import React, { useRef, useState } from 'react'
import { Download, ExternalLink, SearchCheck } from 'lucide-react'
import { api, fileUrl, shortId } from './api'
import { Badge, Busy, Field, Modal, Mol } from './common'
import { Comparison } from './layering'
import Materials from './materials'

function EvidenceLink({project, documentId, hit}) {
  return <a href={fileUrl(project,documentId,hit.page)} target="_blank" rel="noreferrer">
    {hit.label} · 原件第 {hit.page} 页 <ExternalLink size={13}/>
  </a>
}

function PriorFindings({project, before, after, number, title}) {
  const current = new Map((after||[]).map(row=>[row.claim_id+':'+row.document_id,row]))
  const rows = before?.length ? before : after || []
  return <section className="stack">
    <h3>{title}</h3>
    <p className="muted">明确命中指已录入的具体结构表示一致。文字、通式和新颖性由 IP 核查。</p>
    {rows.map(row=>{
      const revised=current.get(row.claim_id+':'+row.document_id)
      const hits=[...new Map([...row.matches,...(revised?.matches||[])].map(hit=>[hit.evidence_id,hit])).values()]
      const stereo=[...new Map([...(row.stereo_review||[]),...(revised?.stereo_review||[])].map(hit=>[hit.evidence_id,hit])).values()]
      const reasons=[...new Set([...(row.review_reasons||[]),...(revised?.review_reasons||[])])]
      const metadata=[row.publication,row.published].filter(Boolean).join(' · ')
      return <article key={row.claim_id+':'+row.document_id} className="layer-claim prior-result">
        <div className="form-strip"><strong>权利要求 {number(row.claim_id)} · {row.title}</strong>
          {metadata&&<span className="muted">{metadata}</span>}
          <a href={fileUrl(project,row.document_id)} target="_blank" rel="noreferrer">打开原件 <ExternalLink size={13}/></a>
        </div>
        <div className="chips">
          {before?.length&&<Badge tone={row.matches.length?'warn':''}>改前明确命中 {row.matches.length} 条</Badge>}
          {revised&&<Badge tone={revised.matches.length?'warn':''}>本版明确命中 {revised.matches.length} 条</Badge>}
          {!before?.length&&!revised&&<Badge>明确命中 {row.matches.length} 条</Badge>}
          {reasons.length>0&&<Badge tone="warn">待人工核查</Badge>}
        </div>
        {hits.map(hit=><div key={hit.evidence_id} className="prior-hit">
          <span>{before?.length&&row.matches.some(item=>item.evidence_id===hit.evidence_id)?'改前命中 ':''}
            {revised?.matches.some(item=>item.evidence_id===hit.evidence_id)?'本版命中 ':''}</span>
          <EvidenceLink project={project} documentId={row.document_id} hit={hit}/>
          <code>{hit.smiles}</code>
        </div>)}
        {stereo.map(hit=><div key={hit.evidence_id} className="prior-hit">
          <span>构型需核对</span><EvidenceLink project={project} documentId={row.document_id} hit={hit}/>
          <code>{hit.smiles}</code>
        </div>)}
        {reasons.length>0&&<ul className="layer-findings">{reasons.map(reason=><li key={reason}>{reason}</li>)}</ul>}
      </article>
    })}
  </section>
}

export default function PriorArt({project,data,version,selectedRefs,setSelectedRefs,reviewable,run,refresh,openEditor,onLatest,onLayering,onHistory,onStructure,onRestore}) {
  const root='/projects/'+project
  const revision=version?.revision
  const result=version?.job.result
  const current=revision?.id===data.project.head_id
  const saved=revision?.stage===3
  const editing=current&&(saved||(revision?.stage===1||revision?.stage===2)&&revision.reviewed_at)
  const [documents,setDocuments]=useState(revision?.data.prior_document_ids||[])
  const [excluded,setExcluded]=useState([])
  const [dependent,setDependent]=useState({})
  const [preview,setPreview]=useState(null)
  const [composing,setComposing]=useState(false)
  const [dialog,setDialog]=useState('')
  const [error,setError]=useState('')
  const [formError,setFormError]=useState('')
  const [busy,setBusy]=useState(false)
  const results=useRef(null)
  const materials=useRef(null)
  const number = id => {
    const index=version?.claims.findIndex(claim=>claim.id===id) ?? -1
    return index<0 ? id : index+1
  }
  const materialRows=data.documents.filter(row=>row.kind==='prior')
  const plan={base_revision_id:revision?.id, document_ids:documents, excluded_structures:excluded, dependent_structures:dependent}
  const key=JSON.stringify(plan)
  const tested=preview?.result
  const stale=Boolean(tested&&key!==preview.key)
  const scopeBlocked=!result||result.issues.length||result.pending.length||result.unassigned_ids.length||
    result.claim_blockers?.length||result.scope==='finite'&&(!result.complete||result.claim_issues.length)
  const editable=editing&&(!saved||composing)
  const candidates=new Map((tested?.before||[]).flatMap(row=>row.matches.map(hit=>[hit.smiles,hit])))

  async function calculate() {
    setError('');setBusy(true)
    try {
      const value=await api(root+'/prior-art/preview',{method:'POST',body:plan})
      setPreview({key,result:value})
      requestAnimationFrame(()=>results.current?.scrollIntoView({block:'start'}))
    } catch(error) {setError(error.message)}
    finally {setBusy(false)}
  }
  function selectDocument(id, checked) {
    setDocuments(items=>checked?[...items,id]:items.filter(item=>item!==id))
    setExcluded([]);setDependent({});setPreview(null);setError('')
  }
  function toggleExclusion(key, checked) {
    setExcluded(items=>checked?[...items,key]:items.filter(item=>item!==key))
    if (checked) setDependent(previous=>Object.fromEntries(
      Object.entries(previous).map(([claim,items])=>[claim,items.filter(item=>item!==key)]),
    ))
  }
  async function save(note) {
    setBusy(true);setFormError('')
    try {
      if (dialog==='confirm') {
        await api(root+'/revisions/'+revision.id+'/review',{method:'POST',body:{note}})
      } else {
        await api(root+'/prior-art/revisions',{method:'POST',body:{plan,preview_token:tested.preview_token,reason:note}})
      }
      setDialog('');await refresh();window.scrollTo(0,0)
    } catch(error) {setFormError(error.message)}
    finally {setBusy(false)}
  }

  if (!editing&&!saved) return <section className="panel"><div className="panel-head">
    <div><h2>现有技术对照与修订</h2><p>请先确认当前基础稿或分层稿，再进入本阶段。</p></div>
    <button className="button secondary small" onClick={()=>{onLatest();onLayering()}}>查看草稿</button>
  </div></section>

  return <div className="layer-workspace prior-workspace">
    <section className="panel">
      <div className="panel-head"><div><h2>现有技术对照与修订</h2>
        <p>{saved?'修订版本':revision.stage===1?'已确认基础稿':'已确认分层稿'} {shortId(revision.id)}
          {saved&&' · 改前版本 '+shortId(revision.parent_id)}</p></div>
        <div className="toolbar">
          {saved&&result&&<a className="button secondary small" href={'/api'+root+'/revisions/'+revision.id+'/word'}><Download size={16}/>导出 Word</a>}
          {revision.reviewed_at?<Badge tone="good">{revision.reviewed_locally?'本机已确认':'IP 已确认'}</Badge>:
            <Badge tone="warn">待 IP 确认</Badge>}
        </div>
      </div>
      {saved&&<div className="panel-padding stack">
        {revision.data.reason&&<p><strong>修订理由</strong>　{revision.data.reason}</p>}
        {version.review_note&&<p><strong>IP 复核记录</strong>　{version.review_note}</p>}
        {result?<><PriorFindings {...{project,number}} before={revision.data.prior_review?.before} after={result.prior_comparison} title="已保存的对照结果"/>
          {version.delta&&<p>相对改前保留 {version.delta.retained_ids.length} 个输入编号。
            {version.delta.excluded_ids.length>0&&' 排除编号 '+version.delta.excluded_ids.join('、')+'。'}</p>}
          <Comparison comparison={version.prior_comparison} result={result} draft={version.layering_draft}/>
        </>:version.job.status==='failed'?<div className="alert error">{version.job.error}</div>:<Busy>正在核算修订稿…</Busy>}
        {current&&<div className="toolbar">
          {!revision.reviewed_at&&reviewable&&<button className="button primary small" disabled={Boolean(scopeBlocked)}
            onClick={()=>{setFormError('');setDialog('confirm')}}>确认本版本</button>}
          {result&&!composing&&<button className="button secondary small" onClick={()=>setComposing(true)}>重新对照与修订</button>}
        </div>}
      </div>}
    </section>
    {editable&&<>
      <details className="panel layer-details" ref={materials} open={materialRows.length===0||undefined}>
        <summary>准备现有技术材料 <span>{materialRows.length} 份</span></summary>
        <Materials {...{project,data,selectedRefs,setSelectedRefs,reviewable,run,refresh,openEditor}} priorOnly/>
      </details>
      <section className="panel">
        <div className="panel-head"><div><h2>指定本次对比材料</h2>
          <p>仅使用本次勾选的原件。上传后由 IP 从对应页录入可明确识别的具体结构。</p></div><SearchCheck size={18}/></div>
        <div className="panel-padding stack">
          {materialRows.length===0&&<button className="button secondary small" onClick={()=>{
            materials.current.open=true;materials.current.scrollIntoView({block:'start'})
          }}>上传现有技术 PDF</button>}
          {materialRows.map(row=><label className="check-inline prior-material" key={row.id}>
            <input type="checkbox" checked={documents.includes(row.id)} disabled={busy||row.status!=='ready'}
              onChange={event=>selectDocument(row.id,event.target.checked)}/>
            <strong>{row.title}</strong>
            <span className="muted">{row.status==='ready'?[row.publication,row.published].filter(Boolean).join(' · '):
              row.status==='failed'?'解析失败，请回材料区更换原件':'等待 PDF 解析'}</span>
          </label>)}
          {!tested&&<button className="button primary small" disabled={!documents.length||busy} onClick={calculate}>
            {busy?'正在对照…':'开始对照'}</button>}
          {!tested&&error&&<div role="alert" className="alert error">{error}</div>}
        </div>
      </section>
      {tested&&<section className="panel panel-padding stack" ref={results}>
        <PriorFindings {...{project,number}} before={tested.before} after={tested.after} title="材料对照结果"/>
        <section className="stack prior-actions">
          <h3>拟调整的结构</h3>
          {candidates.size>0?<fieldset className="checks prior-choices"><legend>排除明确命中的结构</legend>
            {[...candidates.values()].map(hit=><label key={hit.smiles}>
              <input type="checkbox" disabled={busy} checked={excluded.includes(hit.smiles)}
                onChange={event=>toggleExclusion(hit.smiles,event.target.checked)}/>
              排除 {hit.smiles}
            </label>)}</fieldset>:<p className="muted">暂无明确命中的具体结构。可记录本次对照结果并继续人工复核。</p>}
          {tested.before_ranges.filter(row=>row.parent).map(row=>{
            const available=row.structures.filter(smiles=>!excluded.includes(smiles))
            const chosen=dependent[row.claim_id]??available
            const labels=tested.comparison.input_ids
            return <details key={row.claim_id} className="inline-details">
              <summary>进一步限定从属项 {number(row.claim_id)}</summary>
              <fieldset className="checks prior-choices"><legend>选择该从属项保留的结构</legend>
                {available.map(smiles=><label key={smiles}><input type="checkbox" disabled={busy}
                  checked={chosen.includes(smiles)} onChange={event=>setDependent({...dependent,[row.claim_id]:
                    event.target.checked?[...chosen,smiles]:chosen.filter(item=>item!==smiles)})}/>
                  {labels[smiles]?.length?'保留输入编号 '+labels[smiles].join('、'):'保留 '+smiles}
                  {labels[smiles]?.length&&<small className="muted">　{smiles}</small>}
                </label>)}
                {!available.length&&<span>所有结构均被排除，请调整选择。</span>}
              </fieldset>
            </details>
          })}
          <button className="button primary small" disabled={busy} onClick={calculate}>{busy?'正在试算…':'试算修订范围'}</button>
        </section>
        {error&&<div role="alert" className="alert error">{error}</div>}
        {stale&&<p className="alert warn" role="status">结构选择已更改，请重新试算后保存。</p>}
        {!!tested.findings.length&&<div className="alert warn"><div><strong>条款范围待处理</strong>
          <ul className="layer-findings">{tested.findings.map((item,index)=><li key={index}>
            {item.claim_id?'权利要求 '+number(item.claim_id)+' · ':''}{item.reason}</li>)}</ul></div></div>}
        {tested.excluded_input_ids.length>0&&<p className="alert warn">修订后将排除输入编号 {tested.excluded_input_ids.join('、')}。</p>}
        <Comparison comparison={tested.comparison} result={{scope:tested.scope,claim_ranges:tested.ranges}} draft={tested.draft}/>
        {reviewable&&<button className="button primary small prior-save" disabled={busy||stale||tested.blocked}
          onClick={()=>{setFormError('');setDialog('save')}}>保存修订稿</button>}
      </section>}
    </>}
    <div className="toolbar">
      {saved&&<button className="text-button" onClick={onHistory}>查看版本记录</button>}
      {saved&&<button className="text-button" onClick={onStructure}>查看结构与编辑规则</button>}
      {!current&&revision&&revision.batch_id===data.batch?.id&&onRestore&&<button type="button" className="button secondary small" onClick={()=>onRestore(revision)}>恢复为此版本</button>}
      {!current&&<button className="button secondary small" onClick={onLatest}>返回当前版本</button>}
    </div>
    {dialog&&<Modal title={dialog==='save'?'保存现有技术修订稿':'记录人工复核'} onClose={()=>{if(!busy)setDialog('')}}>
      <form className="dialog-form" onSubmit={event=>{
        event.preventDefault();save(new FormData(event.currentTarget).get('note'))
      }}>
        <p>{dialog==='save'?'记录所依据的原件位置、处理理由和保留或排除的范围。':
          '记录 IP 对明确命中、文字和通式及其对本案影响的复核结论。'}</p>
        <Field label={dialog==='save'?'修订理由':'IP 复核依据'}><textarea name="note" rows={4} required maxLength={1600}/></Field>
        {formError&&<div className="alert error" role="alert">{formError}</div>}
        <button className="button primary" disabled={busy}>{busy?'保存中…':dialog==='save'?'保存版本':'确认版本'}</button>
      </form>
    </Modal>}
  </div>
}

import WordLink from '../../components/WordLink'
import {confirmationName,VersionRecord,versionNumber} from '../revisions/VersionRecord'
import React, { useEffect, useRef, useState } from 'react'
import { Download, ExternalLink, ArrowRight } from 'lucide-react'
import { api, revisionWordUrl, fileUrl } from '../../services/api'
import { Badge, Busy, Field, Modal, Mol } from '../../components/WorkbenchUi'
import { Comparison } from '../claims/Layering'
import Materials from './Materials'

function EvidenceLink({project, documentId, hit}) {
  return <a href={fileUrl(project,documentId,hit.page)} target="_blank" rel="noreferrer">
    {hit.label} · 原件第 {hit.page} 页 <ExternalLink size={13}/>
  </a>
}

function HitStructure({smiles}){
  return <div className="prior-structure">
    <Mol compact monochrome smiles={smiles} alt="对照结构"/>
    <details><summary>SMILES</summary><code>{smiles}</code></details>
  </div>
}

function PriorFindings({project, before, after, number, title}) {
  const current = new Map((after||[]).map(row=>[row.claim_id+':'+row.document_id,row]))
  const rows = before?.length ? before : after || []
  const [claim,setClaim]=useState('')
  const [onlyHits,setOnlyHits]=useState(false)
  const claims=[...new Set(rows.map(row=>row.claim_id))]
  const filterable=rows.length>6
  const selected=filterable&&claims.includes(claim)?claim:''
  const hitsRow=row=>row.matches.length||current.get(row.claim_id+':'+row.document_id)?.matches.length
  const visible=rows.filter(row=>!filterable||(!selected||row.claim_id===selected)&&(!onlyHits||hitsRow(row)))
  const needsCheck=row=>[row,current.get(row.claim_id+':'+row.document_id)].some(r=>r?.review_reasons?.length||r?.stereo_review?.length)
  return <section className="stack">
    <h3>{title}</h3>
    <p className="muted">明确命中指已录入的具体结构表示一致。文字、通式和新颖性由 IP 核查。</p>
    {filterable&&<div className="input-find prior-filters">
      {claims.length>1&&<select aria-label="筛选对照权利要求" value={selected} onChange={e=>setClaim(e.target.value)}>
        <option value="">全部权利要求</option>
        {claims.map(id=><option key={id} value={id}>权利要求 {number(id)}</option>)}
      </select>}
      <label className="check-inline"><input type="checkbox" checked={onlyHits}
        onChange={e=>setOnlyHits(e.target.checked)}/>仅看明确命中</label>
      <span>显示 {visible.length} / {rows.length} 项</span>
      {(selected||onlyHits)&&rows.some(needsCheck)&&<strong className="v2-warn">全部结果中 {rows.filter(needsCheck).length} 项需人工核查</strong>}
      {(selected||onlyHits)&&<button className="text-button" onClick={()=>{setClaim('');setOnlyHits(false)}}>清除筛选</button>}
    </div>}
    {!visible.length&&filterable&&<p>没有符合当前筛选条件的记录。</p>}
    {visible.map(row=>{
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
        {!!stereo.length&&<strong className="v2-warn">{stereo.length} 条构型需核对</strong>}
        {(hits.length>0||stereo.length>0)&&<div className="prior-evidence">
        {hits.map(hit=><div key={hit.evidence_id} className="prior-hit">
          <span>{before?.length&&row.matches.some(item=>item.evidence_id===hit.evidence_id)?'改前命中 ':''}
            {revised?.matches.some(item=>item.evidence_id===hit.evidence_id)?'本版命中 ':''}</span>
          <EvidenceLink project={project} documentId={row.document_id} hit={hit}/>
          <HitStructure smiles={hit.smiles}/>
        </div>)}
        {stereo.map(hit=><div key={hit.evidence_id} className="prior-hit">
          <span>构型需核对</span><EvidenceLink project={project} documentId={row.document_id} hit={hit}/>
          <HitStructure smiles={hit.smiles}/>
        </div>)}
        </div>}
        {reasons.length>0&&<ul className="layer-findings">{reasons.map(reason=><li key={reason}>{reason}</li>)}</ul>}
      </article>
    })}
  </section>
}

export default function PriorArt({evidenceEdits={},onEvidenceSaved,project,data,version,phase,go,actor,previewCache,setProgress,selectedRefs,setSelectedRefs,run,refresh,openEditor,onLayering}) {
  const root='/projects/'+project
  const revision=version?.revision
  const result=version?.job.result
  const current=revision?.id===data.project.head_id
  const saved=revision?.stage===3
  const editing=current&&(saved||(revision?.stage===1||revision?.stage===2)&&revision.reviewed_at)
  const position=JSON.stringify(['prior-selection',actor,project,revision?.id])
  // Store only document IDs in the tab. Molecules, trial results and save tokens
  // stay in memory for this project and revision until the page is reloaded.
  const cached=editing&&previewCache.current?.position===position?previewCache.current:null
  const materialRows=data.documents.filter(row=>row.kind==='prior')
  const [documents,setDocuments]=useState(()=>{
    if(cached)return cached.documents
    if(editing)try{
      const ids=JSON.parse(sessionStorage.getItem(position))
      if(Array.isArray(ids))return materialRows.filter(r=>r.status==='ready'&&ids.includes(r.id)).map(r=>r.id)
    }catch{}
    return revision?.data.prior_document_ids||[]
  })
  const [excluded,setExcluded]=useState(cached?.excluded||[])
  const [dependent,setDependent]=useState(cached?.dependent||{})
  const [preview,setPreview]=useState(cached?.preview||null)
  const [composing,setComposing]=useState(cached?.composing||false)
  useEffect(()=>{
    if(!editing)return
    previewCache.current={position,documents,excluded,dependent,preview,composing}
    try{sessionStorage.setItem(position,JSON.stringify(documents))}catch{}
  },[editing,position,documents,excluded,dependent,preview,composing,previewCache])
  const [dialog,setDialog]=useState('')
  const [error,setError]=useState('')
  const [formError,setFormError]=useState('')
  const [busy,setBusy]=useState(false)
  const activePhase=useRef(phase)
  useEffect(()=>{
    activePhase.current=phase
    return ()=>{activePhase.current=null}
  },[phase])
  const number = id => {
    const index=version?.claims.findIndex(claim=>claim.id===id) ?? -1
    return index<0 ? id : index+1
  }
  const plan={base_revision_id:revision?.id, document_ids:documents, excluded_structures:excluded, dependent_structures:dependent}
  const key=JSON.stringify(plan)
  const evidenceKey=JSON.stringify(documents.map(id=>[id,evidenceEdits[id]||0]))
  const changedEvidence=!!preview&&preview.evidenceKey!==evidenceKey
  const tested=changedEvidence?null:preview?.result
  const stale=Boolean(tested&&(key!==preview.key||preview.invalid))
  const scopeBlocked=!result||result.issues.length||result.pending.length||result.unassigned_ids.length||
    result.claim_blockers?.length||result.scope==='finite'&&(!result.complete||result.claim_issues.length)
  const composingView=editing&&(!saved||composing)
  const materialView=editing&&phase==='reference'
  const canCalculate=documents.length>0&&documents.every(id=>materialRows.some(d=>d.id===id&&d.status==='ready'))
  const analysis=phase==='analysis'
  const hasResult=!!tested||saved&&!composingView&&!changedEvidence
  useEffect(()=>{
    if(editing)setProgress({stage:3,head:revision.id,reference:canCalculate,analysis:hasResult&&!stale})
  },[editing,revision?.id,canCalculate,hasResult,stale,setProgress])
  useEffect(()=>{
    if(changedEvidence)setDialog(active=>active==='save'?'':active)
  },[changedEvidence])
  const candidates=new Map((tested?.before||[]).flatMap(row=>row.matches.map(hit=>[hit.smiles,hit])))

  async function calculate(next) {
    if(!canCalculate||busy)return
    setError('');setBusy(true)
    try {
      const value=await api(root+'/prior-art/preview',{method:'POST',body:plan})
      if(!activePhase.current)return
      setPreview({key,evidenceKey,result:value})
      setComposing(true)
      if(next&&activePhase.current===phase)go(next)
    } catch(error) {setError(error.message)}
    finally {setBusy(false)}
  }
  function clearTrial(){
    setExcluded([]);setDependent({});setPreview(null);setError('')
  }
  function selectDocument(id, checked) {
    setDocuments(items=>checked?[...items,id]:items.filter(item=>item!==id))
    clearTrial()
  }
  function toggleExclusion(key, checked) {
    setExcluded(items=>checked?[...items,key]:items.filter(item=>item!==key))
    if (checked) setDependent(previous=>Object.fromEntries(
      Object.entries(previous).map(([claim,items])=>[claim,items.filter(item=>item!==key)]),
    ))
  }
  async function save(note) {
    if(dialog==='save'&&(!tested||stale||tested.blocked||!canCalculate))return
    setBusy(true);setFormError('')
    try {
      if (dialog==='confirm') {
        await api(root+'/revisions/'+revision.id+'/review',{method:'POST',body:{note}})
      } else {
        await api(root+'/prior-art/revisions',{method:'POST',body:{plan,preview_token:tested.preview_token,reason:note}})
      }
      setDialog('');await refresh();window.scrollTo(0,0)
    } catch(error) {
      if(dialog==='save'&&error.status===409){
        setPreview(prev=>prev&&{...prev,invalid:true})
        setDialog('');setError(error.message.replace('请重新试算','请重新核对范围'))
      }else setFormError(error.message)
    }
    finally {setBusy(false)}
  }

  if (!editing&&!saved) return <section className="panel"><div className="panel-head">
    <div><h2>现有技术对照与修订</h2><p>请先确认当前基础稿或分层稿，再进入本阶段。</p></div>
    {onLayering&&<button className="button secondary small" onClick={onLayering}>查看草稿</button>}
  </div></section>

  const count=tested?.before.filter(r=>r.matches.length).length||0
  const pending=tested?.before.filter(r=>r.review_reasons?.length||r.stereo_review?.length).length||0
  const start=<button className="button primary small" disabled={!canCalculate||busy} onClick={()=>calculate('analysis')}>
    {busy?'正在对照…':changedEvidence?'重新对照':'开始对照'}</button>
  const returnToSaved=()=>{setComposing(false);clearTrial();setDocuments(revision.data.prior_document_ids||[]);go('scope')}
  return <div className="layer-workspace prior-workspace st-stage">
    {materialView?<section className="st-references">
      <div className="st-bar">
        <strong>已选 {documents.length} / {materialRows.length} 份</strong>
        {changedEvidence?<strong role="status" className="v2-warn">结构证据已更新，请重新对照。</strong>:
          <span>{documents.length?'':'勾选本次对照的原件'}</span>}
        {saved&&<button className="text-button" disabled={busy} onClick={returnToSaved}>返回已存修订稿</button>}
        {start}
      </div>
      {error&&<p role="alert" className="alert error">{error}</p>}
      <Materials {...{onEvidenceSaved,project,data,selectedRefs,setSelectedRefs,run,openEditor}} priorOnly
        refresh={async()=>{clearTrial();await refresh()}} selection={{ids:documents,toggle:selectDocument,busy}}/>
    </section>:saved&&!composingView?<>

    <section className="panel">
      <div className="panel-head"><div><h2>{revision.title}</h2>
        <p>本稿已用原件 {revision.data.prior_document_ids.length} 份</p></div>
        <div className="toolbar">
          {saved&&result&&(current?<button className="button primary small" onClick={()=>go('document')}>核对正文与导出</button>:
            <WordLink className="button secondary small" href={revisionWordUrl(root,revision.id)}><Download size={16}/>导出修订稿 Word</WordLink>)}
          {revision.reviewed_at?<Badge tone="good">{confirmationName(revision,actor)}</Badge>:
            <Badge tone="warn">待确认</Badge>}
        </div>
      </div>
      {saved&&<div className="panel-padding stack">
        <VersionRecord revision={revision} versions={data.versions} actor={actor}/>
        {Object.hasOwn(revision,'restored_from')&&<p>历史对照依据为{versionNumber(data.versions,revision.prior_before_id)}。下方“改前明确命中”沿用这次历史对照。</p>}
        {revision.data.reason&&<p><strong>修订理由</strong>　{revision.data.reason}</p>}
        {version.review_note&&<p><strong>版本确认说明</strong>　{version.review_note}</p>}
        {result?<><PriorFindings {...{project,number}} before={revision.data.prior_review?.before} after={result.prior_comparison} title="已保存的对照结果"/>
          {Object.hasOwn(revision,'restored_from')&&(version.prior_comparison||version.delta
            ?<p>本次恢复相对{versionNumber(data.versions,revision.parent_id)}的变化</p>
            :<p className="alert warn">本次与{versionNumber(data.versions,revision.parent_id)}的结构对照待核对。</p>)}
          {version.delta&&<p>相对{Object.hasOwn(revision,'restored_from')?'恢复前的当前稿':'改前'}保留 {version.delta.retained_ids.length} 个输入编号。
            {version.delta.excluded_ids.length>0&&' 排除编号 '+version.delta.excluded_ids.join('、')+'。'}</p>}
          {analysis?<button className="button secondary small" onClick={()=>go('scope')}>核对修订范围</button>:
            <Comparison comparison={version.prior_comparison} result={result} draft={version.layering_draft}/>}
        </>:version.job.status==='failed'?<div className="alert error">{version.job.error}</div>:<Busy>正在核算修订稿…</Busy>}
        {current&&<div className="toolbar">
          {!revision.reviewed_at&&<button className="button primary small" disabled={Boolean(scopeBlocked)}
            onClick={()=>{setFormError('');setDialog('confirm')}}>确认本版本</button>}
          {result&&!composing&&<button className="button secondary small" onClick={()=>{setComposing(true);go('reference')}}>重新对照与修订</button>}
        </div>}
      </div>}
    </section>
    </>:!tested?<section className="panel panel-padding stack st-empty">
      <h3>{changedEvidence?'结构证据已更新，请重新对照':analysis?'先对照原件，再逐项核对差异':'先完成对照，再选择修订范围'}</h3>
      <p>{changedEvidence?'旧结果已失效，重新对照后再核对修订范围。':documents.length?'已保留本次勾选的 '+documents.length+' 份原件。请重新对照以读取最新证据。':'请先选择已解析的现有技术原件。'}</p>
      <div className="toolbar"><button className="button secondary small" onClick={()=>go('reference')}>选择对照材料</button>{canCalculate&&start}</div>
      {error&&<p role="alert" className="alert error">{error}</p>}
    </section>:analysis?<section className="panel panel-padding stack">
      <div className="st-bar">
        <strong>本次 {documents.length} 份原件</strong>
        <span>按条款和原件统计 · 改前明确命中 {count} 项 · 待人工核查 {pending} 项</span>
        <button className="button primary small" onClick={()=>go('scope')}>查看修订建议 <ArrowRight size={15}/></button>
      </div>
      {stale&&<p className="alert warn">下方为上一次试算结果。请在修订建议中重新核对范围。</p>}
      <PriorFindings {...{project,number}} before={tested.before} after={tested.after} title="材料对照结果"/>
    </section>:<div className="st-split">
      <aside className="panel st-setup">
        <section className="stack prior-actions">
          <h3>拟调整的结构</h3>
          <p>选择要排除的结构或收窄的从属项。</p>
          <button className="text-button" onClick={()=>go('analysis')}>回查命中与原件</button>
          {candidates.size>0?<fieldset className="checks prior-choices"><legend>排除明确命中的结构</legend>
            {[...candidates.values()].map(hit=><div className="prior-choice" key={hit.smiles}>
              <label><input type="checkbox" aria-label={'排除 '+hit.smiles} disabled={busy} checked={excluded.includes(hit.smiles)}
                onChange={event=>toggleExclusion(hit.smiles,event.target.checked)}/>
                排除 {hit.label} · 第 {hit.page} 页</label>
              <HitStructure smiles={hit.smiles}/>
            </div>)}</fieldset>:<p className="muted">无明确命中，仍需人工复核。</p>}
          {tested.before_ranges.filter(row=>row.parent).map(row=>{
            const available=row.structures.filter(smiles=>!excluded.includes(smiles))
            const chosen=dependent[row.claim_id]??available
            const labels=tested.comparison.input_ids
            return <details key={row.claim_id} className="inline-details">
              <summary>进一步限定从属项 {number(row.claim_id)}</summary>
              <fieldset className="checks prior-choices"><legend>选择该从属项保留的结构</legend>
                {available.map(smiles=><div key={smiles} className="prior-choice"><label><input type="checkbox" disabled={busy}
                  checked={chosen.includes(smiles)} onChange={event=>setDependent({...dependent,[row.claim_id]:
                    event.target.checked?[...chosen,smiles]:chosen.filter(item=>item!==smiles)})}/>
                  {labels[smiles]?.length?'保留输入编号 '+labels[smiles].join('、'):'保留此结构'}
                </label><HitStructure smiles={smiles}/></div>)}
                {!available.length&&<span>所有结构均被排除，请调整选择。</span>}
              </fieldset>
            </details>
          })}
          <button className={'button small '+(stale||tested.blocked?'primary':'secondary')} disabled={busy||!canCalculate} onClick={()=>calculate()}>{busy?'正在试算…':'重新核对范围'}</button>
          {saved&&<button className="text-button" disabled={busy} onClick={returnToSaved}>取消本次修订</button>}
        </section>
      </aside>
      <section className="panel panel-padding stack">
        <div className="st-bar"><strong>范围变化</strong>
          {tested.comparison.complete&&!tested.comparison.added.length&&!tested.comparison.removed.length?
            <span>结构总范围未变，逐项变化见下方</span>:
            <span>新增 {tested.comparison.added.length} 个 · 移除 {tested.comparison.removed.length} 个结构</span>}
          <button className={'button small prior-save '+(stale||tested.blocked||!canCalculate?'secondary':'primary')} disabled={busy||stale||tested.blocked||!canCalculate}
            onClick={()=>{setFormError('');setDialog('save')}}>填写理由并另存</button>
        </div>
        {error&&<div role="alert" className="alert error">{error}</div>}
        {stale&&<p className="alert warn" role="status">结构选择已更改，请重新核对范围后保存。</p>}
        {!!tested.findings.length&&<div className="alert warn"><div><strong>条款范围待处理</strong>
          <ul className="layer-findings">{tested.findings.map((item,index)=><li key={index}>
            {item.claim_id?'权利要求 '+number(item.claim_id)+' · ':''}{item.reason}</li>)}</ul></div></div>}
        {tested.excluded_input_ids.length>0&&<p className="alert warn">修订后将排除输入编号 {tested.excluded_input_ids.join('、')}。</p>}
        <Comparison comparison={tested.comparison} result={{scope:tested.scope,claim_ranges:tested.ranges}} draft={tested.draft}/>
      </section>
    </div>}
    {dialog&&!(dialog==='save'&&changedEvidence)&&<Modal title={dialog==='save'?'保存现有技术修订稿':'记录人工复核'} onClose={()=>{if(!busy)setDialog('')}}>
      <form className="dialog-form" onSubmit={event=>{
        event.preventDefault();save(new FormData(event.currentTarget).get('note'))
      }}>
        {dialog==='save'&&<p>依据当前稿和 {documents.length} 份原件另存新稿，保留改前版本。{tested.excluded_input_ids.length?'将排除输入编号 '+tested.excluded_input_ids.join('、')+'。':''}</p>}
        <p>{dialog==='save'?'记录所依据的原件位置、处理理由和保留或排除的范围。':
          '本次仅确认'+versionNumber(data.versions,revision.id)+'的现有技术修订稿。请记录对明确命中、文字和通式的处理依据，新颖性仍需单独判断。'}</p>
        <Field label={dialog==='save'?'修订理由':'确认依据'}><textarea name="note" rows={4} required maxLength={1600}/></Field>
        {formError&&<div className="alert error" role="alert">{formError}</div>}
        <button className="button primary" disabled={busy}>{busy?'保存中…':dialog==='save'?'保存版本':'确认版本'}</button>
      </form>
    </Modal>}
  </div>
}

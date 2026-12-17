import React, { useState } from 'react'
import { ChevronDown, FlaskConical, Layers, ZoomIn } from 'lucide-react'
import { api, structureUrl } from './api'
import { ActionStatus, Badge, Modal, Mol } from './common'
import GenerationProgress from './GenerationProgress'
import FormulaDesigns, { PrimaryDesign, PositionEvidence } from './FormulaDesigns'
import { prepareOnIntent } from './aiPreview'

export function AssistedFormulaControls({ root, path, available, job, response, selected, reason, canViewLocal, onPreview, refresh }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  async function post(address) {
    setWorking(true); setError('')
    try {
      await api(address, {method:'POST',body:address===path+'/assist'?{confirmed:true,instruction:''}:undefined})
      await refresh()
    } catch (error) { setError(error.message) }
    finally { setWorking(false) }
  }
  const result = response?.result
  const ready = Boolean(result?.draft)
  const active = job && ['queued','running','failed'].includes(job.status)
  return <section className="panel model-formula" aria-label="WorkBuddy 模型通式">
    {working&&<ActionStatus floating>正在提交 WorkBuddy 通式任务…</ActionStatus>}
    {!job&&available&&<div className="model-formula-actions">
      <button type="button" className="button secondary small" disabled={working} {...prepareOnIntent('layout',!working)}
        onClick={()=>post(path+'/assist')}>
        用 WorkBuddy 查找单一通式
      </button>
      <span className="muted">{reason==='position_review'&&'程序已还原整批结构，参考连接位仍待核对。'}
        向 WorkBuddy 发送最多 24 个去掉编号的代表结构及本地环、变量和分组统计。一次比较最多 3 种画法，最多纠错一次，整批在本机核对。</span>
    </div>}
    {active&&<GenerationProgress job={job} onRetry={available&&!working?()=>post(root+'/jobs/'+job.id+'/retry'):undefined}/>}
    {job?.status==='done'&&!response&&<p className="muted" role="status">正在载入模型通式…</p>}
    {ready&&<div className="model-formula-actions">
      <button type="button" className="button secondary small" aria-pressed={selected}
        onClick={()=>onPreview('assisted')}>查看模型单一通式</button>
      {selected&&canViewLocal&&<button type="button" className="button secondary small"
        onClick={()=>onPreview('total')}>查看程序单一通式</button>}
      <span className="muted">本地还原一致 {result.check.verified} 条。</span>
    </div>}
    {result&&!ready&&<p className="muted" role="status">{result.message}</p>}
    {(error||response?.error)&&<p className="alert error" role="alert">{error||response.error}</p>}
  </section>
}

function FormulaThumbnail({ group, label, onView }) {
  return <li>
    <button className="scheme-formula-preview" type="button" aria-label={'查看结构原图 '+(label||group.name)}
      aria-haspopup="dialog" onClick={onView}>
      <img src={structureUrl(group.core, null, true, group.x_sites ?? (group.x1 ? 1 : 0))} alt="" loading="lazy"/>
      <span>{label||group.name}</span>
    </button>
  </li>
}

function validationLabel(track) {
  if (!track || track.job_status !== 'done') return {label:'待核对', tone:'warn'}
  switch (track.validation_status) {
    case 'verified': return {label:'程序核验通过'}
    case 'needs_correction': return {label:'需修正', tone:'warn'}
    case 'expanded': return {label:'存在额外范围', tone:'warn'}
    case 'partial': return {label:'部分核算', tone:'warn'}
    default: return {label:'待核对', tone:'warn'}
  }
}

export default function TotalFormulaComparison({ root, version, job, result, loadError, current, refresh, thumbnail,
                                                 viewingUnique, onPreview, onSwitchScheme, switchingScheme = false,
                                                 onViewOriginal, outcome, alreadyUnique, groupedReference, schemes, inputCount,
                                                 compact = false, actions, expanded, setExpanded, records,
                                                 model, modelBusy, onDesignPreview, onDesignEdit }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [localOriginal, setLocalOriginal] = useState(null)
  const [panel, setPanel] = useState(null)
  const showCompactDesigns = panel?.revision===version.revision.id ? panel.open :
    Boolean(result?.summary?.priority_review||result?.designs?.some(d=>d.summary?.merge_level))
  const path = root+'/revisions/'+version.revision.id+'/total-formula'
  async function post(address) {
    setWorking(true); setError('')
    try {
      await api(address,{method:'POST'})
      await refresh()
    } catch (error) { setError(error.message) }
    finally { setWorking(false) }
  }
  function viewOriginal(mode, group, label) {
    const payload = {group, title:`${mode==='grouped'?'分组通式':'单一通式'} ${label||group.name}`}
    if (onViewOriginal) onViewOriginal(payload)
    else setLocalOriginal(payload)
  }
  const uniqueTrack = schemes?.unique || null
  const groupedTrack = schemes?.grouped || null
  const tried = result?.status === 'verified' && Boolean(result.draft)
  const processing = job && ['queued','running','failed'].includes(job.status)
  const groupedVersion = groupedReference || version
  const references = groupedVersion.stage1_draft?.structures || {}
  const useSavedUnique = Boolean(uniqueTrack || groupedReference || (compact && alreadyUnique))
  const storedDrawing = !useSavedUnique && !result && !loadError && thumbnail
  const uniqueFormulas = uniqueTrack?.formulas?.length
    ? uniqueTrack.formulas
    : useSavedUnique
      ? (version.revision.data.groups || [])
          .filter(item=>version.stage1_draft?.structures[item.name]?.kind==='formula')
          .map(item=>({name:item.name, core:item.core, label:version.stage1_draft?.structures[item.name]?.label,
            x_sites:item.x_sites, x1:item.x1}))
      : tried && result.group
        ? [{name:result.group.name, core:result.group.core,
            label:result.draft?.structures[result.group.name]?.label || '式（I-1）',
            x_sites:result.group.x_sites, x1:result.group.x1}]
        : storedDrawing ? [{...storedDrawing,label:'式（I-1）'}] : []
  const groupedFormulas = groupedTrack?.formulas?.length
    ? groupedTrack.formulas
    : (groupedVersion.revision.data.groups || [])
        .filter(group=>references[group.name]?.kind==='formula')
        .map(group=>({name:group.name, core:group.core, label:references[group.name]?.label,
          x_sites:group.x_sites, x1:group.x1}))
  const fixedCount = groupedTrack?.fixed_count ?? new Set((groupedVersion.revision.data.groups || [])
    .filter(group=>references[group.name]?.kind==='fixed').flatMap(group=>Object.keys(group.assignments))).size
  const canTryTotal = Boolean(!uniqueTrack && outcome?.exact && outcome?.generated_count>1)
  const alignmentNeedsRefresh = result?.needs_update || !result?.alignment
  const switchTo = mode => {
    if (onSwitchScheme) onSwitchScheme(mode)
    else onPreview(mode)
  }
  const originalPreview = !onViewOriginal&&localOriginal&&<Modal title={localOriginal.title+'原图'} wide onClose={()=>setLocalOriginal(null)}>
    <div className="scheme-original">
      <Mol smiles={localOriginal.group.core} monochrome xSites={localOriginal.group.x_sites ?? (localOriginal.group.x1 ? 1 : 0)} alt={localOriginal.title+'结构图'}/>
    </div>
  </Modal>
  const thumbnails = (mode, formulas) => formulas.length>0&&<ul className="scheme-formulas" aria-label={mode==='total'?'单一通式结构':'分组通式结构'}>
    {formulas.map(group=><FormulaThumbnail key={group.name} group={group} label={group.label}
      onView={()=>viewOriginal(mode,group,group.label)}/>)}
  </ul>
  const designPanel = current&&outcome?.exact&&outcome?.generated_count>1&&
    <FormulaDesigns key={version.revision.id} {...{path,job,result,refresh,model,modelBusy,records}}
      disabled={switchingScheme||working} onPreview={onDesignPreview} onEdit={onDesignEdit}
      showPrimary={Boolean(uniqueTrack||alreadyUnique&&compact)} onView={onViewOriginal||setLocalOriginal}/>
  const showingPrimary=current&&expanded&&!compact&&tried&&!uniqueTrack&&result?.summary
  const notices = <>
    {working&&<ActionStatus floating>正在提交单一通式生成任务…</ActionStatus>}
    {(error||loadError)&&<div className="alert error" role="alert">{error||loadError}</div>}
    {(!uniqueTrack||current)&&!groupedReference&&processing&&<GenerationProgress job={job} onRetry={working?undefined:()=>post(root+'/jobs/'+job.id+'/retry')}/>}
    {!useSavedUnique&&!storedDrawing&&job?.status==='done'&&!result&&!loadError&&<p className="muted" role="status">正在读取通式方案…</p>}
    {!uniqueTrack&&!groupedReference&&result&&!tried&&<div className="alert warn" role="status"><p>{result.message}</p>
      {result.status==='search_limited'&&<button className="button secondary small" type="button" disabled={working}
        onClick={()=>post(path+'?refresh=true')}>重新生成单一通式</button>}</div>}
    {!uniqueTrack&&!groupedReference&&tried&&alignmentNeedsRefresh&&<div className="alert warn" role="status">
      <p>旧结果的取代基连接位置待确认。</p>
      <button className="button secondary small" type="button" disabled={working||!current}
        onClick={()=>post(path)}>重新生成单一通式</button>
    </div>}
    {!uniqueTrack&&!groupedReference&&tried&&!alignmentNeedsRefresh&&result.alignment.status!=='consistent'&&
      !showingPrimary?.risks?.includes(result.alignment.message)&&
      <p className="alert warn" role="status">{result.alignment.message||'取代基连接位置待确认。'}</p>}
  </>
  const heading=<h2 id="total-comparison-title" aria-label="基础通式方案">
    {compact ? alreadyUnique?'单一通式':'基础方案' : expanded?'通式方案':viewingUnique?'单一通式':'分组通式'}
  </h2>
  if (compact) {
    return <section className="total-comparison scheme-toolbar" aria-labelledby="total-comparison-title">
      <div className="scheme-bar">{heading}
        {alreadyUnique&&uniqueFormulas.map(group=><button key={group.name} type="button" className="text-button"
          aria-label={'查看结构原图 '+(group.label||group.name)} aria-haspopup="dialog"
          onClick={()=>viewOriginal('total',group,group.label)}><ZoomIn size={15}/>查看结构大图</button>)}
        {!job&&canTryTotal&&current&&<button className="text-button" type="button" disabled={working} onClick={()=>post(path)}>
          {working?'正在提交…':alreadyUnique?'搜索其他通式方案':'尝试生成单一通式'}
        </button>}
        {designPanel&&<button type="button" className="text-button" aria-expanded={showCompactDesigns}
          onClick={()=>setPanel({revision:version.revision.id,open:!showCompactDesigns})}>
          {showCompactDesigns?'收起候选通式':'比较候选通式'}<ChevronDown size={15}/>
        </button>}
        {actions}
      </div>
      {notices}
      {designPanel&&!showCompactDesigns&&!result?.equivalent&&result?.designs?.length>0&&<div className="design-glance" aria-label="候选通式速览">
        {result.designs.slice(0,3).map(({id,summary:s})=><button type="button" key={id} disabled={switchingScheme}
          aria-label={'预览候选 '+s.title} onClick={()=>onDesignPreview(id)}>
          <img alt="" src={structureUrl(s.cores[0],null,true,s.x_sites?.[0]||0)}/>
          <span><strong>{s.title}</strong><small className={s.clean&&!s.blocked?'design-pass':'design-risk'}>
            还原 {s.verified}/{s.total} · {s.variables} 个变量 · {s.blocked?'有锁定冲突':s.clean?'核验通过':'待核对'}</small></span>
        </button>)}
      </div>}
      {showCompactDesigns&&designPanel}{originalPreview}
    </section>
  }
  const uniqueReady = Boolean(uniqueTrack || groupedReference || tried)
  function schemeCard(mode, track, formulas, fixed) {
    const isUnique = mode==='total'
    const selected = isUnique ? viewingUnique : !viewingUnique
    const ready = isUnique ? uniqueReady : true
    const status = validationLabel(track || (isUnique && tried && !alignmentNeedsRefresh
      ? {job_status:'done',validation_status:result.check?.validation?.status} : null))
    const title = isUnique?'单一通式':'分组通式'
    const Icon = isUnique?FlaskConical:Layers
    return <article className={'total-option scheme-option'+(selected&&ready?' selected':'')} aria-label={title}>
      <div className="scheme-info">
        <span className="scheme-title"><Icon size={17}/>{title}</span>
        {ready&&<span className="scheme-badges">
          {selected&&<Badge tone="good">{current?'当前编辑':'正在查看'}</Badge>}
          <Badge tone={status.tone}>{status.label}</Badge>
        </span>}
        {ready&&<div className="scheme-metrics">
          {!isUnique&&<span><strong>{formulas.length}</strong> 套带变量通式</span>}
          {fixed>0&&<span><strong>{fixed}</strong> 个固定结构</span>}
          {track?.verified!=null&&<span>还原一致 {track.verified}{inputCount!=null?' / '+inputCount:''}</span>}
        </div>}
        {current&&isUnique&&tried&&!uniqueTrack&&<PrimaryDesign stats={result.summary} disabled={switchingScheme} records={records}
          onEdit={onDesignEdit}/>}
        {!selected&&ready&&<div className="total-option-actions">
          <button className="button secondary small" type="button" disabled={switchingScheme}
            onClick={()=>switchTo(mode)}>预览{title}草稿</button>
        </div>}
        {isUnique&&!ready&&!canTryTotal&&<p className="muted">当前草稿需先核对，再生成单一通式。</p>}
        {isUnique&&!uniqueTrack&&!groupedReference&&!job&&canTryTotal&&<div className="total-option-actions">
          <button className="button primary small" type="button" disabled={working||!current} onClick={()=>post(path)}>
            <FlaskConical size={15}/>{working?'正在提交…':'尝试生成单一通式'}
          </button>
        </div>}
      </div>
      {(ready||isUnique&&storedDrawing)&&thumbnails(mode,formulas)}
      {isUnique&&expanded&&notices}
    </article>
  }
  return <section className="total-comparison scheme-toolbar" aria-labelledby="total-comparison-title">
    <div className="scheme-bar">{heading}
      <button type="button" className="text-button" aria-expanded={expanded} onClick={()=>setExpanded(v=>!v)}>
        {expanded?'收起通式方案':'比较通式方案'}<ChevronDown size={15}/>
      </button>

      {actions}
    </div>
    {!expanded&&notices}
    {expanded&&<div className="total-comparison-grid">
      {schemeCard('total',uniqueTrack,uniqueFormulas,uniqueTrack?.fixed_count||0)}
      {schemeCard('grouped',groupedTrack,groupedFormulas,fixedCount)}
    </div>}
    {showingPrimary?.projection_examples?.length>0&&<PositionEvidence key={job?.id} stats={showingPrimary} records={records}/>}
    {expanded&&designPanel}
    {originalPreview}
  </section>
}

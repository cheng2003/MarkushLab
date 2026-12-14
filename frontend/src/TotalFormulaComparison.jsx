import React, { useState } from 'react'
import { FlaskConical, Layers } from 'lucide-react'
import { api, structureUrl } from './api'
import { Badge, Modal, Mol } from './common'
import GenerationProgress from './GenerationProgress'

export function AssistedFormulaControls({ root, path, available, job, response, selected, reason, canViewLocal, onPreview, refresh }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  async function post(address) {
    setWorking(true); setError('')
    try {
      await api(address, {method:'POST'})
      await refresh()
    } catch (error) { setError(error.message) }
    finally { setWorking(false) }
  }

  const result = response?.result
  const ready = Boolean(result?.draft)
  const active = job && ['queued','running','failed'].includes(job.status)
  return <section className="panel model-formula" aria-label="WorkBuddy 模型通式">
    {!job&&available&&<div className="model-formula-actions">
      <button type="button" className="button secondary small" disabled={working} onClick={()=>post(path+'/assist')}>
        用 WorkBuddy 查找唯一通式
      </button>
      <span className="muted">{reason==='position_review'&&'程序已回拼整批结构，参考连接位仍待核对。'}
        将本批结构交给企业模型，返回后由本机核对骨架及整组取值。</span>
    </div>}
    {active&&<GenerationProgress job={job} onRetry={available&&!working?()=>post(root+'/jobs/'+job.id+'/retry'):undefined}/>}
    {job?.status==='done'&&!response&&<p className="muted" role="status">正在载入模型通式…</p>}
    {ready&&<div className="model-formula-actions">
      <button type="button" className="button secondary small" aria-pressed={selected}
        onClick={()=>onPreview('assisted')}>查看模型唯一通式</button>
      {selected&&canViewLocal&&<button type="button" className="button secondary small"
        onClick={()=>onPreview('total')}>查看程序唯一通式</button>}
      <span className="muted">本地回拼一致 {result.check.verified} 条。</span>
    </div>}
    {result&&!ready&&<p className="muted" role="status">{result.message}</p>}
    {(error||response?.error)&&<p className="alert error" role="alert">{error||response.error}</p>}
  </section>
}

function FormulaThumbnail({ group, label, active, viewLabel, onView }) {
  return <li>
    <button className="scheme-formula-preview" type="button" aria-label={viewLabel} aria-haspopup="dialog"
      aria-pressed={active} onClick={onView}>
      <img src={structureUrl(group.core, null, true, group.x_sites ?? (group.x1 ? 1 : 0))} alt="" loading="lazy"/>
      <span>{label}</span>
    </button>
  </li>
}

export default function TotalFormulaComparison({ root, version, job, result, loadError, current, refresh,
                                                 preferred, viewingUnique, onPreview, outcome, alreadyUnique,
                                                 groupedReference, selectedGroup, completeGrouping, compact = false }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [original, setOriginal] = useState(null)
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
    onPreview(mode, mode==='grouped'?group.name:undefined)
    setOriginal({group, title:`${mode==='grouped'?(completeGrouping?'分组通式':'通式'):'唯一通式'} ${label}`})
  }

  const tried = result?.status === 'verified' && Boolean(result.draft)
  const processing = job && ['queued','running','failed'].includes(job.status)
  const useSavedUnique = groupedReference || (compact && alreadyUnique)
  const uniqueGroup = useSavedUnique ? version.revision.data.groups[0] : tried ? result.group : null
  const uniqueDraft = useSavedUnique ? version.stage1_draft : result?.draft
  const uniqueLabel = uniqueGroup && uniqueDraft?.structures[uniqueGroup.name]?.label
  const uniquePreview = uniqueLabel&&<ul className="scheme-formulas" aria-label="唯一通式结构">
    <FormulaThumbnail group={uniqueGroup} label={uniqueLabel} active={viewingUnique||compact}
      viewLabel={'查看唯一通式 '+uniqueLabel} onView={()=>viewOriginal('total',uniqueGroup,uniqueLabel)}/>
  </ul>
  const originalPreview = original&&<Modal title={original.title+'原图'} wide onClose={()=>setOriginal(null)}>
    <div className="scheme-original">
      <Mol smiles={original.group.core} monochrome xSites={original.group.x_sites ?? (original.group.x1 ? 1 : 0)} alt={original.title+'结构图'}/>
    </div>
  </Modal>

  if (compact) {
    const message = alreadyUnique
      ? `当前基础稿已经是整批单一通式，回拼一致 ${outcome.verified_ids.length} 条。`
      : !outcome?.exact
        ? '当前草稿尚未完成精确覆盖，整批总通式对比暂不可用。'
        : outcome.generated_count<2
          ? '当前批次只有一种结构。'
          : result?.message || '尚未试算整批总通式。'
    return <section className="panel total-comparison" aria-labelledby="total-comparison-title">
      <div className="panel-head"><div><h2 id="total-comparison-title">基础通式方案</h2>
        <p>{message}</p></div></div>
      {alreadyUnique&&uniquePreview}
      {!job && outcome?.exact && outcome.generated_count>1 && current && <div className="total-option-actions">
        <button className="button secondary small" type="button" disabled={working}
          onClick={()=>post(path)}><FlaskConical size={15}/>{working?'正在提交…':alreadyUnique?'试算其他通式方案':'试算唯一通式'}</button>
      </div>}
      {processing && <GenerationProgress job={job} onRetry={working?undefined:()=>post(root+'/jobs/'+job.id+'/retry')}/>}
      {job?.status==='done'&&!result&&!loadError&&<p className="muted" role="status">正在载入试算结果…</p>}
      {alreadyUnique&&result?.status!=='verified'&&result?.message&&<p className="muted" role="status">{result.message}</p>}
      {(error||loadError)&&<div className="alert error" role="alert">{error||loadError}</div>}
      {originalPreview}
    </section>
  }

  const ready = Boolean(groupedReference || tried)
  const uniqueVerified = groupedReference ? outcome.verified_ids.length : result?.check?.verified
  const uniqueCount = groupedReference ? uniqueVerified : Object.keys(result?.group?.assignments || {}).length
  const groupedVersion = groupedReference || version
  const references = groupedVersion.stage1_draft.structures
  const formulas = groupedVersion.revision.data.groups.filter(group=>references[group.name]?.kind==='formula')
  const baseLabel = completeGrouping ? '分组通式' : '基础草稿'
  const ungroupedCount = new Set(groupedVersion.revision.data.groups
    .filter(group=>references[group.name]?.kind==='fixed').flatMap(group=>Object.keys(group.assignments))).size
  const groupedOutcome = groupedReference?.job.result || outcome
  const groupedCoverage = groupedOutcome?.exact
    ? `已列组合精确覆盖 ${groupedOutcome.verified_ids.length} / ${uniqueCount || groupedOutcome.verified_ids.length}`
    : groupedOutcome?.scope==='open' ? '部分核算' : '待核对差异'
  const alignmentNeedsRefresh = result?.needs_update || !result?.alignment

  return <section className="panel total-comparison" aria-labelledby="total-comparison-title">
    <div className="panel-head"><h2 id="total-comparison-title">基础通式方案</h2></div>
    <div className="total-comparison-grid">
      <article className={'total-option scheme-option'+(viewingUnique&&ready?' selected':'')} aria-label="唯一通式">
        <button className="scheme-selector" type="button" aria-label="查看唯一通式方案" aria-pressed={viewingUnique&&ready} disabled={!ready}
          onClick={()=>onPreview('total')}>
          <span className="total-option-heading">
            <span className="scheme-title"><FlaskConical size={17}/>唯一通式</span>
            <span className="scheme-badges"><Badge tone={!groupedReference&&tried&&!preferred?'warn':''}>
              {groupedReference?(current?'当前基础稿':'历史基础稿'):tried?(preferred?'优先方案':'待核对'):result?'未找到':'优先试算'}</Badge>
              {viewingUnique&&ready&&<Badge tone="good">当前查看</Badge>}</span>
          </span>
          <span className="total-option-description">整批分子共用一套通式，R 位和 X 位按输入中出现的整组取值限定。</span>
          {ready&&<span className="scheme-metrics">
            <span><strong>1</strong> 套带变量通式</span>
            <span className="scheme-coverage">已列组合精确覆盖 {uniqueVerified} / {uniqueCount}</span>
          </span>}
        </button>
        {uniquePreview}
        {!groupedReference&&(error||loadError)&&<div className="alert error" role="alert">{error||loadError}</div>}
        {!groupedReference&&!job&&<div className="total-option-actions"><button className="button primary small" type="button" disabled={working||!current}
          onClick={()=>post(path)}><FlaskConical size={15}/>{working?'正在提交…':'试算唯一通式'}</button></div>}
        {!groupedReference&&processing&&<GenerationProgress job={job} onRetry={working?undefined:()=>post(root+'/jobs/'+job.id+'/retry')}/>}
        {!groupedReference&&job?.status==='done'&&!result&&!loadError&&<p className="muted" role="status">正在载入试算结果…</p>}
        {!groupedReference&&result&&!tried&&<div className="alert warn" role="status"><p>{result.message}</p>
          {result.status==='search_limited'&&<button className="button secondary small" type="button" disabled={working}
            onClick={()=>post(path+'?refresh=true')}>重新试算唯一通式</button>}</div>}
        {!groupedReference&&tried&&alignmentNeedsRefresh&&<div className="alert warn" role="status">
          <p>请重新试算以核对旧结果的连接位置。</p>
          <button className="button secondary small" type="button" disabled={working||!current}
            onClick={()=>post(path)}>重新试算唯一通式</button>
        </div>}
        {!groupedReference&&tried&&!alignmentNeedsRefresh&&result.alignment.status!=='consistent'&&
          <p className="alert warn" role="status">{result.alignment.message||'通式连接位置待核对。'}</p>}
      </article>
      <article className={'total-option scheme-option'+(!viewingUnique?' selected':'')} aria-label={baseLabel}>
        <button className="scheme-selector" type="button" aria-label={completeGrouping?'查看分组通式方案':'查看基础草稿'}
          aria-pressed={!viewingUnique} onClick={()=>onPreview('grouped')}>
          <span className="total-option-heading">
            <span className="scheme-title"><Layers size={17}/>{baseLabel}</span>
            <span className="scheme-badges"><Badge>{groupedReference?.automatic_grouping?'自动归组':
              groupedReference?(completeGrouping?'原分组方案':'原基础稿'):current?'当前基础稿':'历史草稿'}</Badge>
              {!viewingUnique&&<Badge tone="good">当前查看</Badge>}</span>
          </span>
          <span className="total-option-description">{completeGrouping?'按共同骨架分组，由各组通式覆盖全部输入。':
            `${ungroupedCount} 条输入未能归入通式，具体结构可在基础草稿中核对。`}</span>
          <span className="scheme-metrics">
            <span><strong>{formulas.length}</strong> 套带变量通式</span>
            <span className="scheme-coverage">{groupedCoverage}</span>
          </span>
        </button>
        {formulas.length>0&&<ul className="scheme-formulas" aria-label={completeGrouping?'分组通式结构':'基础草稿中的通式'}>
          {formulas.map(group=>{
            const {label} = references[group.name]
            return <FormulaThumbnail key={group.name} group={group} label={label} active={!viewingUnique&&selectedGroup===group.name}
              viewLabel={(completeGrouping?'查看分组 ':'查看通式 ')+label} onView={()=>viewOriginal('grouped',group,label)}/>
          })}
        </ul>}
      </article>
    </div>
    {originalPreview}
  </section>
}

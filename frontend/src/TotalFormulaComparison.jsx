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
                                                 preferred, viewingUnique, onPreview, onSwitchScheme, switchingScheme = false,
                                                 onViewOriginal, outcome, alreadyUnique, groupedReference, schemes, inputCount,
                                                 selectedGroup, completeGrouping, compact = false }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [localOriginal, setLocalOriginal] = useState(null)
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
    const payload = {group, title:`${mode==='grouped'?'分组通式':'唯一通式'} ${label}`}
    if (onViewOriginal) onViewOriginal(payload)
    else setLocalOriginal(payload)
    if (onSwitchScheme && current) onSwitchScheme(mode, mode==='grouped'?group.name:undefined)
    else onPreview(mode, mode==='grouped'?group.name:undefined)
  }

  const tried = result?.status === 'verified' && Boolean(result.draft)
  const processing = job && ['queued','running','failed'].includes(job.status)
  const uniqueTrack = schemes?.unique || null
  const groupedTrack = schemes?.grouped || null
  const useSavedUnique = Boolean(uniqueTrack || groupedReference || (compact && alreadyUnique))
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
        : []
  const uniquePreview = uniqueFormulas.length>0&&<ul className="scheme-formulas" aria-label="唯一通式结构">
    {uniqueFormulas.map(item=>
      <FormulaThumbnail key={item.name} group={item} label={item.label} active={viewingUnique||compact}
        viewLabel={'查看唯一通式 '+item.label} onView={()=>viewOriginal('total',item,item.label)}/>)}
  </ul>
  const originalPreview = !onViewOriginal&&localOriginal&&<Modal title={localOriginal.title+'原图'} wide onClose={()=>setLocalOriginal(null)}>
    <div className="scheme-original">
      <Mol smiles={localOriginal.group.core} monochrome xSites={localOriginal.group.x_sites ?? (localOriginal.group.x1 ? 1 : 0)} alt={localOriginal.title+'结构图'}/>
    </div>
  </Modal>

  if (compact) {
    const message = alreadyUnique
      ? `当前已是「唯一通式」（1 套带变量通式，回拼一致 ${outcome.verified_ids.length} 条）。`
      : !outcome?.exact
        ? '当前草稿存在待核对项或额外结构，处理完（或开启关联限定）后即可试算唯一通式。'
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

  const ready = Boolean(uniqueTrack || groupedReference || tried)
  const totalCount = inputCount ?? outcome?.verified_ids?.length ?? Object.keys(result?.group?.assignments || {}).length
  const uniqueVerified = uniqueTrack ? uniqueTrack.verified
    : groupedReference ? outcome.verified_ids.length
    : result?.check?.verified
  const uniqueExact = uniqueTrack ? uniqueTrack.exact : Boolean(groupedReference || tried)
  const uniqueCoverage = uniqueVerified == null ? '核算中'
    : uniqueExact ? `已列组合精确覆盖 ${uniqueVerified} / ${totalCount || uniqueVerified}`
    : `回拼一致 ${uniqueVerified} / ${totalCount || uniqueVerified}`
  const groupedVersion = groupedReference || version
  const references = groupedVersion.stage1_draft?.structures || {}
  const groupedFormulas = groupedTrack?.formulas?.length
    ? groupedTrack.formulas
    : (groupedVersion.revision.data.groups || [])
        .filter(group=>references[group.name]?.kind==='formula')
        .map(group=>({name:group.name, core:group.core, label:references[group.name]?.label,
          x_sites:group.x_sites, x1:group.x1}))
  const baseLabel = '分组通式'
  const ungroupedCount = groupedTrack
    ? groupedTrack.fixed_count
    : new Set((groupedVersion.revision.data.groups || [])
        .filter(group=>references[group.name]?.kind==='fixed').flatMap(group=>Object.keys(group.assignments))).size
  const groupedVerified = groupedTrack ? groupedTrack.verified : (groupedReference?.job.result || outcome)?.verified_ids?.length
  const groupedExact = groupedTrack ? groupedTrack.exact : (groupedReference?.job.result || outcome)?.exact
  const groupedScope = groupedTrack ? groupedTrack.scope : (groupedReference?.job.result || outcome)?.scope
  const groupedCoverage = groupedExact
    ? `已列组合精确覆盖 ${groupedVerified} / ${totalCount || groupedVerified}`
    : groupedScope==='open' ? '部分核算'
    : groupedVerified != null ? `回拼一致 ${groupedVerified} / ${totalCount || groupedVerified}` : '待核对差异'
  const alignmentNeedsRefresh = !uniqueTrack && (result?.needs_update || !result?.alignment)
  const canTryTotal = Boolean(!uniqueTrack && outcome?.exact && outcome?.generated_count>1)
  const switchTo = mode => {
    if (onSwitchScheme && current) onSwitchScheme(mode)
    else onPreview(mode)
  }

  return <section className="panel total-comparison" aria-labelledby="total-comparison-title">
    <div className="panel-head"><h2 id="total-comparison-title">基础通式方案</h2>
      {switchingScheme&&<span className="muted" role="status">正在切换方案…</span>}</div>
    <div className="total-comparison-grid">
      <article className={'total-option scheme-option'+(viewingUnique&&ready?' selected':'')} aria-label="唯一通式">
        <button className="scheme-selector" type="button" aria-label="查看唯一通式方案" aria-pressed={viewingUnique&&ready}
          disabled={!ready||switchingScheme} onClick={()=>switchTo('total')}>
          <span className="total-option-heading">
            <span className="scheme-title"><FlaskConical size={17}/>唯一通式</span>
            <span className="scheme-badges">
              <Badge tone={!uniqueTrack&&!groupedReference&&((tried&&!preferred)||(!tried&&!canTryTotal))?'warn':''}>
                {uniqueTrack
                  ? (uniqueTrack.reviewed_at ? '已确认' : viewingUnique ? '当前草稿' : '独立草稿')
                  : groupedReference ? (current?'当前基础稿':'历史基础稿')
                  : tried ? (preferred?'可切换编辑':'待核对')
                  : !canTryTotal ? '需先核对'
                  : result ? '未找到' : '可试算'}
              </Badge>
              {viewingUnique&&ready&&<Badge tone="good">当前编辑</Badge>}
            </span>
          </span>
          <span className="total-option-description">{!uniqueTrack&&!groupedReference&&!tried&&!canTryTotal
            ? '处理完当前草稿的待核对项（或开启关联限定消除额外结构）后，即可试算唯一通式。'
            : uniqueTrack
              ? '独立的单一通式正式草稿，与分组通式互不覆盖，可随时切换并完整编辑。'
              : '整批分子共用一套通式；点击即可切换为独立正式草稿并完整编辑。'}</span>
          {ready&&<span className="scheme-metrics">
            <span><strong>{uniqueTrack ? uniqueTrack.formula_count : 1}</strong> 套带变量通式</span>
            {uniqueTrack?.fixed_count>0&&<span><strong>{uniqueTrack.fixed_count}</strong> 个固定结构</span>}
            <span className="scheme-coverage">{uniqueCoverage}</span>
          </span>}
        </button>
        {uniquePreview}
        {!uniqueTrack&&!groupedReference&&(error||loadError)&&<div className="alert error" role="alert">{error||loadError}</div>}
        {!uniqueTrack&&!groupedReference&&!job&&canTryTotal&&<div className="total-option-actions"><button className="button primary small" type="button" disabled={working||!current}
          onClick={()=>post(path)}><FlaskConical size={15}/>{working?'正在提交…':'试算唯一通式'}</button></div>}
        {!uniqueTrack&&!groupedReference&&processing&&<GenerationProgress job={job} onRetry={working?undefined:()=>post(root+'/jobs/'+job.id+'/retry')}/>}
        {!uniqueTrack&&!groupedReference&&job?.status==='done'&&!result&&!loadError&&<p className="muted" role="status">正在载入试算结果…</p>}
        {!uniqueTrack&&!groupedReference&&result&&!tried&&<div className="alert warn" role="status"><p>{result.message}</p>
          {result.status==='search_limited'&&<button className="button secondary small" type="button" disabled={working}
            onClick={()=>post(path+'?refresh=true')}>重新试算唯一通式</button>}</div>}
        {!uniqueTrack&&!groupedReference&&tried&&alignmentNeedsRefresh&&<div className="alert warn" role="status">
          <p>请重新试算以核对旧结果的连接位置。</p>
          <button className="button secondary small" type="button" disabled={working||!current}
            onClick={()=>post(path)}>重新试算唯一通式</button>
        </div>}
        {!uniqueTrack&&!groupedReference&&tried&&!alignmentNeedsRefresh&&result.alignment.status!=='consistent'&&
          <p className="alert warn" role="status">{result.alignment.message||'通式连接位置待核对。'}</p>}
      </article>
      <article className={'total-option scheme-option'+(!viewingUnique?' selected':'')} aria-label={baseLabel}>
        <button className="scheme-selector" type="button" aria-label="查看分组通式方案"
          aria-pressed={!viewingUnique} disabled={switchingScheme} onClick={()=>switchTo('grouped')}>
          <span className="total-option-heading">
            <span className="scheme-title"><Layers size={17}/>{baseLabel}</span>
            <span className="scheme-badges">
              <Badge>{groupedTrack
                ? (groupedTrack.reviewed_at ? '已确认' : !viewingUnique ? '当前草稿' : '独立草稿')
                : groupedReference?.automatic_grouping ? '自动归组'
                : groupedReference ? '原分组方案' : current ? '当前草稿' : '历史草稿'}</Badge>
              {!viewingUnique&&<Badge tone="good">当前编辑</Badge>}
            </span>
          </span>
          <span className="total-option-description">{ungroupedCount===0
            ? '独立的分组通式正式草稿，与唯一通式互不覆盖，可随时切换并完整编辑。'
            : `按共同骨架分组，另有 ${ungroupedCount} 条输入以固定结构保留，与唯一通式独立编辑。`}</span>
          <span className="scheme-metrics">
            <span><strong>{groupedFormulas.length}</strong> 套带变量通式</span>
            {ungroupedCount>0&&<span><strong>{ungroupedCount}</strong> 个固定结构</span>}
            <span className="scheme-coverage">{groupedCoverage}</span>
          </span>
        </button>
        {groupedFormulas.length>0&&<ul className="scheme-formulas" aria-label="分组通式结构">
          {groupedFormulas.map(group=>{
            const label = group.label || references[group.name]?.label
            return <FormulaThumbnail key={group.name} group={group} label={label} active={!viewingUnique&&selectedGroup===group.name}
              viewLabel={'查看分组 '+label} onView={()=>viewOriginal('grouped',group,label)}/>
          })}
        </ul>}
      </article>
    </div>
    {originalPreview}
  </section>
}

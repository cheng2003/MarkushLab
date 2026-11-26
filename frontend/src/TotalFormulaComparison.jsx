import React, { useState } from 'react'
import { FlaskConical, Layers } from 'lucide-react'
import { api } from './api'
import { Badge } from './common'
import GenerationProgress from './GenerationProgress'

function fields(metrics, grouped = false) {
  const sizes = metrics.fixed_atoms
  const min = Math.min(...sizes)
  const max = Math.max(...sizes)
  const atoms = min === max ? min : `${min}–${max}`
  return `${sizes.length>1?'每组 ':''}${atoms} 个骨架重原子${metrics.x_sites?' · '+metrics.x_sites+' 个 X 位':''} · ${grouped?'合计 ':''}${metrics.r_sites} 个 R 位 · ${metrics.combinations} 组取值`
}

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

export default function TotalFormulaComparison({ root, version, job, result, loadError, current, refresh,
                                                 preferred, viewingUnique, onPreview, outcome, alreadyUnique,
                                                 groupedReference, compact = false }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const path = root+'/revisions/'+version.revision.id+'/total-formula'

  async function post(address) {
    setWorking(true); setError('')
    try {
      await api(address,{method:'POST'})
      await refresh()
    } catch (error) { setError(error.message) }
    finally { setWorking(false) }
  }

  const tried = result?.status === 'verified' && Boolean(result.draft)
  const ready = Boolean(groupedReference || tried)
  const uniqueVerified = groupedReference ? outcome.verified_ids.length : result?.check?.verified
  const uniqueCount = groupedReference ? uniqueVerified : Object.keys(result?.group?.assignments || {}).length
  const references = (groupedReference || version).stage1_draft.structures
  const structureRefs = Object.values(references)
  const fixedCount = structureRefs.filter(item=>item.kind==='fixed').length
  const formulaCount = structureRefs.length - fixedCount
  const processing = job && ['queued','running','failed'].includes(job.status)
  const groupedOutcome = groupedReference?.job.result || outcome
  const groupedCoverage = groupedOutcome?.exact
    ? `精确覆盖 ${groupedOutcome.verified_ids.length} / ${uniqueCount || groupedOutcome.verified_ids.length}`
    : groupedOutcome?.scope==='open' ? '部分核算' : '待核对差异'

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
      {!job && outcome?.exact && outcome.generated_count>1 && current && <div className="total-option-actions">
        <button className="button secondary small" type="button" disabled={working}
          onClick={()=>post(path)}><FlaskConical size={15}/>{working?'正在提交…':alreadyUnique?'试算其他通式方案':'试算唯一通式'}</button>
      </div>}
      {processing && <GenerationProgress job={job} onRetry={working?undefined:()=>post(root+'/jobs/'+job.id+'/retry')}/>}
      {job?.status==='done'&&!result&&!loadError&&<p className="muted" role="status">正在载入试算结果…</p>}
      {alreadyUnique&&result?.status!=='verified'&&result?.message&&<p className="muted" role="status">{result.message}</p>}
      {(error||loadError)&&<div className="alert error" role="alert">{error||loadError}</div>}
    </section>
  }

  return <section className="panel total-comparison" aria-labelledby="total-comparison-title">
    <div className="panel-head"><div><h2 id="total-comparison-title">基础通式方案</h2>
      <p>优先展示核对通过的唯一通式，也可按系列查看分组通式。</p></div>
    </div>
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
          <span className="total-option-description">整批分子共用一套通式，R 位和 X 位按 CSV 中出现的整组取值限定。</span>
          {ready&&<span className="scheme-metrics">
            <span><strong>1</strong> 套带变量通式</span>
            <span className="scheme-coverage">精确覆盖 {uniqueVerified} / {uniqueCount}</span>
          </span>}
        </button>
        {!groupedReference&&(error||loadError)&&<div className="alert error" role="alert">{error||loadError}</div>}
        {!groupedReference&&!job&&<div className="total-option-actions"><button className="button primary small" type="button" disabled={working||!current}
          onClick={()=>post(path)}><FlaskConical size={15}/>{working?'正在提交…':'试算唯一通式'}</button></div>}
        {!groupedReference&&processing&&<GenerationProgress job={job} onRetry={working?undefined:()=>post(root+'/jobs/'+job.id+'/retry')}/>}
        {!groupedReference&&job?.status==='done'&&!result&&!loadError&&<p className="muted" role="status">正在载入试算结果…</p>}
        {!groupedReference&&result&&!tried&&<div className="alert warn" role="status"><p>{result.message}</p>
          {result.status==='search_limited'&&<button className="button secondary small" type="button" disabled={working}
            onClick={()=>post(path+'?refresh=true')}>重新试算唯一通式</button>}</div>}
        {!groupedReference&&tried&&<details className="inline-details scheme-technical">
          <summary>对齐与技术详情</summary>
          <p className="muted">{fields(result.metrics)}。最大片段 {result.metrics.max_fragment_atoms} 个重原子。</p>
          <div className="chips"><Badge>漏 {result.check.missing} · 多 {result.check.extra}</Badge>
            {result.check.stereo_warnings>0&&<Badge tone="warn">保留 {result.check.stereo_warnings} 条未指定立体信息</Badge>}</div>
          <div className={'alert '+(result.alignment?.status==='consistent'?'good':'warn')} role="status">
            {result.needs_update?'此结果来自旧算法，重新试算可核对可变原子和结构位置。':
              result.alignment?.message||'旧结果尚未核对参考位置，请重新试算唯一通式。'}
            {result.alignment?.reference_id&&<span> 共同参考为编号 {result.alignment.reference_id}。</span>}
            {Boolean(result.alignment?.review_ids?.length)&&<p>参考对齐待复核编号：{result.alignment.review_ids.join('、')}</p>}
            {Boolean(result.alignment?.unassessed_ids?.length)&&<p>参考匹配不足编号：{result.alignment.unassessed_ids.join('、')}</p>}
            {(!result.alignment||result.needs_update)&&<button className="button secondary small" type="button" disabled={working}
              onClick={()=>post(path)}>重新试算唯一通式</button>}
          </div>
        </details>}
      </article>
      <article className={'total-option scheme-option'+(!viewingUnique?' selected':'')} aria-label="分组通式">
        <button className="scheme-selector" type="button" aria-label="查看分组通式方案" aria-pressed={!viewingUnique} onClick={()=>onPreview('grouped')}>
          <span className="total-option-heading">
            <span className="scheme-title"><Layers size={17}/>分组通式</span>
            <span className="scheme-badges"><Badge>{groupedReference?'原分组方案':current?'当前基础稿':'历史草稿'}</Badge>
              {!viewingUnique&&<Badge tone="good">当前查看</Badge>}</span>
          </span>
          <span className="total-option-description">按共同骨架分系列，每个系列单独写通式，通常能保留更多固定结构。</span>
          <span className="scheme-metrics">
            <span><strong>{formulaCount}</strong> 套带变量通式{fixedCount>0?` · 另有 ${fixedCount} 个固定结构`:''}</span>
            <span className="scheme-coverage">{groupedCoverage}</span>
          </span>
        </button>
        {!groupedReference&&result?.baseline&&<details className="inline-details scheme-technical"><summary>技术详情</summary>
          <p className="muted">{fields(result.baseline,true)}</p></details>}
      </article>
    </div>
  </section>
}

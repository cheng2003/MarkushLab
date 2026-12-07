import React, { useEffect, useState } from 'react'
import { Download, FileText, Layers3 } from 'lucide-react'
import { api, shortId, structureUrl } from './api'
import { Badge, Modal, Mol } from './common'
import { ChainClassPreview } from './LinkedRChoices'
import GenerationProgress from './GenerationProgress'

function siteName(site, siteLabels) {
  return siteLabels?.[String(site)] || `R${site}`
}

function linkedNames(block) {
  return block.linked_sites?.join(block.linked_chain ? '—' : '、') || '相连 R 位'
}

function LinkedReviewRow({ block, splitPath, onEdit }) {
  const [counts, setCounts] = useState(null)
  const chained = block.linked_chain && block.linked_sites.length > 2
  useEffect(()=>{
    if (!chained || !splitPath) return
    let active = true
    api(splitPath, {method:'POST', body:{group:block.group, summary_only:true}})
      .then(summary=>{if (active) setCounts(summary)})
      .catch(()=>{})
    return ()=>{active = false}
  },[chained, splitPath, block.group])

  const target = counts?.missing_sites.length
    ? counts.missing_sites.map(site=>siteName(Number(site.slice(1)), block.site_labels)).join('、')
    : linkedNames(block)
  const details = [counts?.choices && `${counts.choices} 条有多个可选切法`,
    counts?.retainable && `${counts.retainable} 条可一起保留原通式`,
    counts?.manual > (counts?.retainable || 0) && `${counts.manual-(counts.retainable||0)} 条需进一步核对`,
    counts?.ready && `${counts.ready} 条有唯一切法`].filter(Boolean)
  return <div className="draft-review-row">
    <div aria-live="polite">
      <strong>{counts?.pending ? `${target} 有 ${counts.pending} 条待处理` : `${target} 的取值待核对`}</strong>
      {details.length>0&&<p>{details.join('，')}。</p>}
    </div>
    {onEdit&&<button type="button" className="button primary small" onClick={()=>onEdit(block.group)}>
      {counts?.retainable ? '处理剩余分子' : block.linked_chain ? '查看分组' : '查看取值'}
    </button>}
  </div>
}

function AuditDetails({ issues, linked }) {
  const grouped = new Map()
  for (const issue of issues) {
    const boundary = issue.lastIndexOf(' · ')
    const reason = boundary < 0 ? issue : issue.slice(boundary+3)
    const locations = grouped.get(reason) || []
    locations.push(boundary < 0 ? '' : issue.slice(0,boundary))
    grouped.set(reason, locations)
  }
  return <details className="draft-review-details">
    <summary>{linked?'查看成文差异原因':`成文核对详情（${issues.length} 处）`}</summary>
    <ul>{[...grouped].map(([reason, locations])=><li key={reason}>
      <strong>{reason}{locations.length>1 && `（${locations.length} 处）`}</strong>
      {locations.some(Boolean)&&<ul className="draft-review-locations">
        {locations.map((location,index)=>location&&<li key={index}>{location}</li>)}
      </ul>}
    </li>)}</ul>
  </details>
}

function LinkedChainReport({report, structure, onApply}) {
  const [skipped,setSkipped]=useState([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const ready=report.status==='ready'
  const applied=report.status==='applied'
  const selected=report.classes.filter(item=>!skipped.includes(item.ids[0]))
  const count=selected.reduce((sum,item)=>sum+item.ids.length,0)
  const labels=Object.fromEntries(Object.entries(structure?.site_labels||{}).map(([site,label])=>['R'+site,label]))
  async function apply() {
    setBusy(true);setError('')
    try { await onApply(report.job_id,selected.map(item=>item.ids[0])) }
    catch (err) { setError(err.message) }
    finally { setBusy(false) }
  }
  const classList=<div className="chain-class-list">{report.classes.map(item=>{
    const id=item.ids[0]
    const omitted=skipped.includes(id)
    return <ChainClassPreview key={id} item={item} labels={labels} skipped={omitted} action={ready&&onApply&&
      <button type="button" className="button secondary small" disabled={busy}
        onClick={()=>setSkipped(previous=>omitted?previous.filter(key=>key!==id):[...previous,id])}>
        {omitted?'纳入本次确认':'暂不采用此类'}
      </button>}/>
  })}</div>
  return <section className="chain-review-card" aria-label="AI 归类结果">
    <div className="chain-review-card-head">
      <div className="chain-review-title">
        <span className="chain-review-icon"><Layers3 size={18} aria-hidden="true"/></span>
        <div>
          <h4>{ready?'AI 归类建议':applied?'已应用的归类结果':'AI 归类结果'}</h4>
          <p>{ready?'核对代表结构后，可一次采用选中的类别。'
            : applied?'可展开查看批量处理采用的切口。':'本次没有生成可采用的类别。'}</p>
        </div>
      </div>
      {!!report.assigned&&<span className="chain-review-count">
        <strong>{report.assigned}</strong> 条{report.classes.length>0&&<> · {report.classes.length} 类</>}
      </span>}
    </div>
    {report.classes.length>0&&(applied
      ? <details className="chain-applied-details"><summary>查看类别和代表结构</summary>{classList}</details>
      : classList)}
    {ready&&onApply&&<div className="chain-review-actions">
      <small>已选 {selected.length} 类，共 {count} 条</small>
      <button type="button" className="button primary small" disabled={busy||!count} onClick={apply}>
        {busy?'正在保存…':'采用建议并重算'}
      </button>
    </div>}
    {error&&<p role="alert" className="field-error">{error}</p>}
  </section>
}

function FragmentDialog({ fragment, onClose, onRemoveSplit }) {
  const [removing, setRemoving] = useState(false)
  const [error, setError] = useState('')
  const endpoints = fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')
  const subSiteLabel = siteName(fragment.sub_site, fragment.site_labels)
  const isSubTemplate = fragment.sub_role === 'template'
  const isSubValue = fragment.sub_role === 'value'
  const title = isSubTemplate
    ? `${subSiteLabel} 子位点骨架（${(fragment.sub_variables || []).join('、')}）`
    : isSubValue
      ? `${(fragment.sub_variables || []).join(' / ')} 的取值片段`
      : fragment.label

  async function undoSplit() {
    if (!onRemoveSplit || !fragment.sub_definition_id || removing) return
    setRemoving(true); setError('')
    try {
      await onRemoveSplit({ id: fragment.sub_definition_id, group: fragment.sub_group })
      onClose()
    } catch (err) {
      setError(err.message || '撤销失败，请重试。')
    } finally {
      setRemoving(false)
    }
  }

  return <Modal title={title} onClose={()=>{if (!removing) onClose()}}>
    <div className="dialog-form">
      <Mol smiles={fragment.smiles} monochrome substituent alt={fragment.label+'结构'}/>
      {isSubTemplate ? <p className="muted">波浪线端接回 {subSiteLabel}，图中标注的子变量（{(fragment.sub_variables || []).join('、')}）已在下文定义。</p>
        : isSubValue ? <p className="muted">该片段由 {subSiteLabel} 的具体取代基自动拆分得到，波浪线端接回子位点骨架。</p>
        : fragment.linked_value ? <p className="muted">各波浪线端接到哪里，见正文该取值旁的说明。</p>
        : fragment.sites.length>1 ? <p className="muted">图中波浪线端自左至右依次连接 {(fragment.end_order || fragment.sites).map(site=>siteName(site, fragment.site_labels)).join('、')}。</p>
        : <p className="muted">波浪线处接回 {endpoints || '对应变量位'}。</p>}
      <FragmentInputs fragment={fragment}/>
      {error&&<p className="field-error" role="alert">{error}</p>}
      {fragment.sub_manual&&fragment.sub_definition_id&&onRemoveSplit&&<div className="modal-footer">
        <button type="button" className="button secondary" disabled={removing} onClick={undoSplit}>
          {removing?'正在撤销…':'撤销此子 R 位拆分'}
        </button>
      </div>}
    </div>
  </Modal>
}

function FragmentInputs({ fragment }) {
  const ids = fragment.input_ids || []
  return ids.length>0&&<details className="draft-fragment-inputs">
    <summary>对应输入编号（{ids.length}）</summary>
    <small>{ids.join('、')}</small>
  </details>
}

function StructureReviewTable({ title, columns, rows }) {
  if (!rows?.length) return null
  return <table className="draft-review-table">
    <caption>{title}</caption>
    <thead><tr>{columns.map(column=><th key={column} scope="col">{column}</th>)}</tr></thead>
    <tbody>{rows.map((row,index)=><tr key={index}>{row.map((cell,column)=><td key={column}>{cell}</td>)}</tr>)}</tbody>
  </table>
}

export default function Stage1ClaimPreview({ draft, version, outcome, source, selectedGroup, onSelectGroup,
                                             onEditFigure, onEditLinked, linkedSplitPath, onRemoveSplit, wordPath, schemeLabel,
                                             comparing, totalCheck, alignment, chainAiJob, chainReport, onApplyChain }) {
  const [fragment, setFragment] = useState(null)
  const [removingSplitId, setRemovingSplitId] = useState(null)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const assigning = ['queued','running'].includes(chainAiJob?.status)
  const wordReady = version.job.status === 'done'&&!assigning
  const exact = Boolean(totalCheck || outcome?.exact)
  const positionReview = (totalCheck || alignment) && alignment?.status !== 'consistent'
  const needsReview = !exact || !draft.text_audit?.ok || positionReview
  const coverageLabel = exact ? '精确覆盖' : outcome?.scope==='open' ? '部分核算' :
    outcome ? '待核对差异' : version.job.progress
  const verified = totalCheck?.verified ?? outcome?.verified_ids.length
  const figures = new Map(draft.fragments.map(item=>[item.label,item]))
  const fragmentLocations = new Map()
  for (const block of draft.body) {
    for (const part of block.display_parts || []) {
      for (const {label} of part.structures || []) {
        const locations = fragmentLocations.get(label) || new Map()
        const edit = block.fragment_edit
        const key = edit ? [edit.group, edit.linked_site, edit.split_id].join(':') : ''
        locations.set(key, edit)
        fragmentLocations.set(label, locations)
      }
    }
  }
  const fixed = [...new Map(draft.body.flatMap(block=>block.figures || []).map(item=>[item.group,item])).values()]
  const subDefinitions = draft.sub_definitions || []
  const pendingLinked = [...new Map(draft.body.filter(block=>block.kind==='formula' && block.linked_r_pending)
    .map(block=>[block.group,block])).values()]
  const auditIssues = draft.text_audit?.issues || []
  const reviewCard = pendingLinked.length>0 || auditIssues.length>0
  const coverageText = verified!=null ? `回拼一致 ${verified} / ${source?.records.length??'—'}` : ''
  const structureReview = draft.structure_review
  const wordUrl = new URL('/api'+wordPath, window.location.origin)
  wordUrl.searchParams.set('chemdraw', 'true')
  wordUrl.searchParams.set('image_fallback', 'true')

  async function exportSchemeWord(event) {
    event.preventDefault()
    if (exporting) return
    setExporting(true)
    setExportError('')
    try {
      const response = await fetch(wordUrl)
      if (!response.ok) {
        const error = await response.json().catch(()=>({}))
        throw new Error(error.detail || 'Word 导出失败，请稍后重试。')
      }
      const file = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = file
      link.download = response.headers.get('Content-Disposition')?.match(/filename=([\w.-]+\.docx)/i)?.[1] || 'markush.docx'
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(()=>URL.revokeObjectURL(file), 1000)
    } catch (error) { setExportError(error.message) }
    finally { setExporting(false) }
  }

  function editFigure(item, isFragment = false, location = undefined) {
    if (onEditFigure) onEditFigure(item, isFragment, location)
    else if (isFragment) setFragment(item)
  }

  async function removeSplit(split) {
    if (!onRemoveSplit || removingSplitId) return
    setRemovingSplitId(split.id)
    try { await onRemoveSplit(split) }
    finally { setRemovingSplitId(null) }
  }

  function definition(block) {
    if (!block.display_parts) return block.text
    return block.display_parts.map((part, index)=>'text' in part ? part.text :
      <span className={'draft-structure-options'+(part.multiline?' multiline':'')} key={index}>
        {part.structures.map(({label,separator}, option)=>{
          const fragment = figures.get(label)
          const location = block.fragment_edit
          const description = location?.split_id
            ? location.template_label === label
              ? `${location.site_label} 子位点骨架结构式`
              : `${location.variables.join('、')} 的取值结构式`
            : location?.linked_site
              ? `${location.site_label} 相连变量的取值结构式`
              : fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')+'的片段结构式'
          return <span className="draft-structure-option" key={option}>
            <button type="button" className="draft-structure-button" data-fragment={label} data-size={fragment.size}
              aria-label={(onEditFigure?'编辑':'查看')+description} onClick={()=>editFigure(fragment,true,location)}>
              <img src={structureUrl(fragment.smiles, null, true, 0, true)} alt={description} loading="lazy"/>
            </button>
            {separator&&<span>{separator}</span>}
          </span>
        })}
      </span>)
  }

  return <section className="draft-preview draft-document" aria-labelledby="stage1-word-heading">
    <div className="draft-document-head">
      <div><h3 id="stage1-word-heading"><FileText size={18}/>{comparing?schemeLabel+' · 基础权利要求草稿':'基础马库什权利要求草稿'}</h3>
        <div className="version-meta">
          {schemeLabel&&<Badge tone={totalCheck?'good':''}>{schemeLabel}</Badge>}
          {!reviewCard&&wordReady&&needsReview&&<Badge tone="warn">待核对稿</Badge>}
          {(!reviewCard||exact)&&<Badge tone={exact?'good':'warn'}>{coverageLabel}</Badge>}
          {!reviewCard&&draft.text_audit&&<Badge tone={draft.text_audit.ok?'good':'warn'}>{draft.text_audit.ok?'成文核对通过':'成文待核对'}</Badge>}
          {!totalCheck&&<code>{shortId(version.revision.id)}</code>}
          {!reviewCard&&coverageText&&<small className="claim-scope">{coverageText}</small>}
        </div>
      </div>
      {wordReady&&<div className="title-actions"><a className="button secondary small" href={wordUrl.pathname+wordUrl.search}
        aria-disabled={exporting||undefined} onClick={exportSchemeWord}>
        <Download size={16}/>{exporting?'正在导出…':'导出方案 Word'}
      </a></div>}
    </div>
    {exportError&&<p className="field-error" role="alert">{exportError}</p>}
    <p className="draft-scope-note">{onEditFigure
      ? '点击片段图可在画布上修改。保存后生成新版本并重新核算。'
      : '点击片段图可查看结构及对应编号。'}</p>
    {assigning&&<GenerationProgress job={chainAiJob}/>}
    {!assigning&&chainReport&&<LinkedChainReport key={chainReport.job_id+chainReport.status} report={chainReport}
      structure={draft.structures[chainReport.group]} onApply={onApplyChain}/>}
    {!assigning&&reviewCard&&<section className="draft-review-card" aria-label="草稿待核对">
      <div className="draft-review-meta">
        {!pendingLinked.length&&<strong>成文待核对</strong>}
        {coverageText&&<span>{coverageText}</span>}
        {outcome?.scope==='open'&&<span>部分核算</span>}
        {!!outcome?.extras?.length&&<span>额外覆盖 {outcome.extras.length} 条</span>}
        {positionReview&&<span>通式连接位置待核对</span>}
        {chainAiJob?.status==='failed'&&<span>本次自动归属未完成，请查看待处理分组。</span>}
      </div>
      {pendingLinked.map(block=><LinkedReviewRow key={block.group} block={block} splitPath={linkedSplitPath} onEdit={onEditLinked}/>)}
      {auditIssues.length>0&&<AuditDetails issues={auditIssues} linked={pendingLinked.length>0}/>}
    </section>}
    {subDefinitions.length>0&&<div className="draft-sub-definitions" aria-label="已拆分的子 R 位">
      <strong>已拆分的子 R 位：</strong>
      <div className="chips">
        {subDefinitions.map(split=><span className="chip split-summary-chip" key={split.id}>
          <span>{split.formula_label} · {split.site_label || `R${split.site}`} → {split.variables.join('、')}（覆盖 {split.matched_count} 种片段）</span>
          {onRemoveSplit&&<button type="button" className="text-button" disabled={Boolean(removingSplitId)}
            onClick={()=>removeSplit(split)} aria-label={`撤销 ${split.site_label || `R${split.site}`} 的 ${split.variables.join('、')} 拆分`}>
            {removingSplitId===split.id?'撤销中…':'撤销'}
          </button>}
        </span>)}
      </div>
    </div>}
    <div className="draft-paper">
      {draft.body.map((block,index)=>{
        if (block.kind==='text') return <p className={'draft-line '+block.role} key={index}>{definition(block)}</p>
        if (block.kind==='formula') return <figure className="draft-formula" key={index}>
          <Mol smiles={block.smiles} xSites={block.x_sites} monochrome alt={block.label+'结构式'}
            onEdit={onEditFigure ? ()=>editFigure(block) : undefined} editLabel={'编辑结构 '+block.label}/>
          <figcaption>
            <button type="button" className={'chip '+(selectedGroup===block.group?'selected':'')}
              aria-pressed={selectedGroup===block.group} onClick={()=>onSelectGroup(block.group)}>{block.label}</button>
            {block.linked_r&&!block.linked_r_pending&&onEditLinked&&<button type="button" className="button secondary small"
              onClick={()=>onEditLinked(block.group)}>{block.linked_chain&&block.linked_sites.length===2 ? '调整切分位置' : '核对相连变量'}</button>}
          </figcaption>
        </figure>
        return <div className="draft-figure-grid" key={index}>
          {block.figures.map(item=><figure key={item.group}>
            <Mol smiles={item.smiles} monochrome alt={item.label+'结构式'}
              onEdit={onEditFigure ? ()=>editFigure(item) : undefined} editLabel={'编辑结构 '+item.label}/>
            <figcaption>{item.label}</figcaption>
          </figure>)}
        </div>
      })}
      {(structureReview||draft.fragments.length>0)&&<details className="draft-fragment-inputs">
        <summary>结构核对记录</summary>
        {alignment?.message&&<p>{alignment.message}</p>}
        {!!alignment?.review_ids?.length&&<p>参考对齐待复核编号 · {alignment.review_ids.join('、')}</p>}
        {!!alignment?.unassessed_ids?.length&&<p>参考匹配不足编号 · {alignment.unassessed_ids.join('、')}</p>}
        <StructureReviewTable title="输入编号与结构" columns={['结构编号','输入编号','SMILES']} rows={structureReview?.groups}/>
        <StructureReviewTable title="限定组与输入编号" columns={['权利要求','式号','限定组','输入编号']} rows={structureReview?.inputs}/>
        <StructureReviewTable title="取代基连接位置对照" columns={['权利要求','式号','连接位','名称','片段 SMILES']} rows={structureReview?.mappings}/>
        {draft.fragments.length>0&&<><h4>片段与原始分子对照</h4><ul className="draft-fragment-sources">{draft.fragments.map(item=>{
          const locations = [...(fragmentLocations.get(item.label)?.entries() || [['',undefined]])]
          return <li key={item.label}>
            {locations.map(([key, location])=><button type="button" className="text-button" key={key}
              onClick={()=>editFigure(item,true,location)}>
              {item.label}{locations.length>1&&(location ? ` · ${location.group} ${location.site_label}` : ' · 普通片段')}
            </button>)}
            <span>{item.input_ids?.join('、') || '无对应输入编号'}</span>
          </li>
        })}</ul></>}
      </details>}
      {!!fixed.length&&<select className="draft-fixed-select" aria-label="查看固定结构" value={fixed.some(item=>item.group===selectedGroup)?selectedGroup:''}
        onChange={event=>onSelectGroup(event.target.value||null)}>
        <option value="">查看固定结构（{fixed.length} 个）</option>
        {fixed.map(item=><option key={item.group} value={item.group}>{item.label}</option>)}
      </select>}
    </div>
    {fragment&&<FragmentDialog fragment={fragment} onClose={()=>setFragment(null)} onRemoveSplit={onRemoveSplit}/>}
  </section>
}

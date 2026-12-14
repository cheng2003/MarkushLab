import React, { useEffect, useState } from 'react'
import { Download, FileText, Layers3 } from 'lucide-react'
import { api, structureUrl } from './api'
import { Modal, Mol, formatPatentText } from './common'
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
  const grouped = block.linked_graph || (block.linked_chain && block.linked_sites.length > 2)
  useEffect(()=>{
    if (!grouped || !splitPath) return
    let active = true
    api(splitPath, {method:'POST', body:{group:block.group, summary_only:true}})
      .then(summary=>{if (active) setCounts(summary)})
      .catch(()=>{})
    return ()=>{active = false}
  },[grouped, splitPath, block.group])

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
      {counts?.retainable ? '处理剩余分子' : (block.linked_chain || block.linked_graph) ? '查看分组' : '查看取值'}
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

const checkNames = {inputs:'输入记录', variables:'变量定义', reconstruction:'逐分子还原',
  assignments:'变量归属', fragments:'正文片段', scope:'成文范围'}
const checkStatus = {verified:'完整核验通过', needs_correction:'存在待修正项',
  partial:'范围核算未完成', expanded:'成文范围有扩展'}

function IntegrityReport({report, onLocate}) {
  const [open,setOpen] = useState(false)
  const [filter,setFilter] = useState('')
  const items = report.fragments.filter(item=>!filter || [item.group,...item.sites,item.term,...item.input_ids]
    .some(text=>text.toLowerCase().includes(filter.toLowerCase())))
  const hasFragmentProblem = report.fragments.some(item=>!item.emitted || item.pending_ids?.length)
  return <details className="inline-details integrity-report compact-meta" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary className={hasFragmentProblem?'integrity-warning':''}>
      {report.status==='verified'
        ? `完整核验通过 · 反查片段来源（${report.fragments.length}）`
        : `反查片段来源（${report.fragments.length}）${hasFragmentProblem?' · 有待核对片段':''}`}
    </summary>
    {open&&<>
      <div className="chips">{Object.entries(report.checks).map(([key,ok])=>
        <span key={key} className={'chip'+(ok?'':' integrity-warning')}>{checkNames[key]} · {ok?'通过':'待核对'}</span>)}</div>
      {report.equivalent_ids.length>0&&<p>{report.equivalent_ids.length} 条存在等价片段映射，已保留候选位置。</p>}
      <input type="search" value={filter} aria-label="筛选变量取值" placeholder="输入变量名、通式、编号或片段"
        onChange={event=>setFilter(event.target.value.trim())}/>
      <div className="integrity-list">{items.map(item=>
        <div key={JSON.stringify([item.group,item.slots,item.term])}>
          <strong>{item.group} · {item.parent&&`${item.parent} → `}{item.sites.join('、')||'未定位'}</strong> <code>{item.term}</code>
          {!item.emitted&&<strong className="integrity-warning"> {item.kind==='unresolved'?'尚未确定取值':'正文未列出'}</strong>}
          <div>{item.input_ids.map(id=><button type="button" key={id} className="text-button" onClick={()=>onLocate(id)}>
            {id}{item.pending_ids.includes(id)?'（待核对）':''}
          </button>)}</div>
        </div>)}
        {!items.length&&<p>没有符合条件的变量取值。</p>}
      </div>
    </>}
  </details>
}

function DraftScope({scope, inputCount}) {
  const pending = scope.missing_ids.length || scope.unverified_ids.length
  return <details className="inline-details compact-meta" aria-label="成文范围核对">
    <summary>成文覆盖 {scope.covered_ids.length} / {inputCount}
      {scope.extra_examples.length>0&&' · 可生成已列组合之外的结构（点击查看示例）'}
    </summary>
    {!!pending&&<p>
      {scope.complete?'未命中编号':'待核对编号'} {([...scope.missing_ids,...scope.unverified_ids]).join('、')}
    </p>}
    {!!scope.limited_groups?.length&&<p>已按正文列出的关联条件核对允许组合。</p>}
    {scope.child_combinations>0&&<p>另核对了 {scope.child_combinations} 组子变量独立搭配。</p>}
    {scope.input_issue_count>0&&<p>{scope.input_issue_count} 条输入待确认。</p>}
    {scope.review.map(reason=><p key={reason}>{reason}</p>)}
    {scope.work_limited&&<p>已达到组合核算上限。</p>}
    {!!scope.extra_examples.length&&<>
      <p>以下结构可由正文列出的变量取值组合生成。若需要保留特定搭配，请复核关联条件。</p>
      <div className="chips">{scope.extra_examples.map(example=>
        <Mol key={example.smiles} compact monochrome smiles={example.smiles} alt="已列组合之外的结构示例"/>)}
      </div>
    </>}
    {scope.examples_limited&&<p>已列出部分新增结构示例。</p>}
  </details>
}

function LinkedChainReport({report, structure, onApply, splitPath, onSaveRepair, onEditLinked}) {
  const [skipped,setSkipped]=useState([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [adjustOpen,setAdjustOpen]=useState(false)
  const [instruction,setInstruction]=useState('')
  const [reclassifying,setReclassifying]=useState(false)
  const [customProposal,setCustomProposal]=useState(null)
  const ready=report.status==='ready'
  const applied=report.status==='applied'
  const activeClasses=customProposal ? (customProposal.classes || []) : report.classes
  const activeAssigned=customProposal
    ? activeClasses.reduce((sum,item)=>sum+item.ids.length,0)
    : report.assigned
  const canApply=customProposal
    ? Boolean(onSaveRepair && customProposal.repair_preview?.can_apply!==false)
    : Boolean(ready && onApply)
  const selected=activeClasses.filter(item=>!skipped.includes(item.ids[0]))
  const count=selected.reduce((sum,item)=>sum+item.ids.length,0)
  const labels=Object.fromEntries(Object.entries(structure?.site_labels||{}).map(([site,label])=>['R'+site,label]))
  async function apply() {
    setBusy(true);setError('')
    try {
      if (customProposal) {
        const selectedIds=selected.flatMap(item=>item.ids)
        const proposed=Object.fromEntries(selectedIds
          .filter(id=>Object.hasOwn(customProposal.assignments||{},id))
          .map(id=>[id,customProposal.assignments[id]]))
        await onSaveRepair(report.group,proposed,Object.keys(proposed))
      } else {
        await onApply(report.job_id,selected.map(item=>item.ids[0]))
      }
    }
    catch (err) { setError(err.message) }
    finally { setBusy(false) }
  }
  async function reclassify() {
    if (!splitPath || !instruction.trim()) return
    setReclassifying(true);setError('')
    try {
      const result=await api(splitPath,{method:'POST',body:{
        group:report.group, ai_classify:true, instruction:instruction.trim(),
      }})
      if (result.classes?.length) {
        setCustomProposal(result)
        setSkipped([])
      } else {
        setError(result.skipped_families
          ? '部分候选超出模型输入上限，未生成通过校验的新归类。可改为手动选切法。'
          : '按当前要求未生成通过回拼校验的归类，可调整描述或改为手动选切法。')
      }
    } catch (err) { setError(err.message) }
    finally { setReclassifying(false) }
  }
  const classList=<div className="chain-class-list">{activeClasses.map(item=>{
    const id=item.ids[0]
    const omitted=skipped.includes(id)
    return <ChainClassPreview key={id} item={item} labels={labels} skipped={omitted} action={(ready||customProposal)&&(onApply||onSaveRepair)&&
      <button type="button" className="button secondary small" disabled={busy||reclassifying}
        onClick={()=>setSkipped(previous=>omitted?previous.filter(key=>key!==id):[...previous,id])}>
        {omitted?'纳入本次确认':'暂不采用此类'}
      </button>}/>
  })}</div>
  const showAdjustTrigger=Boolean((ready||report.status==='empty'||customProposal)&&(splitPath||onEditLinked))
  return <section className="chain-review-card" aria-label="AI 归类结果">
    <div className="chain-review-card-head">
      <div className="chain-review-title">
        <span className="chain-review-icon"><Layers3 size={18} aria-hidden="true"/></span>
        <div>
          <h4>{customProposal?'按指定要求生成的归类建议':ready?'AI 归类建议':applied?'已应用的归类结果':'AI 归类结果'}</h4>
          <p>{customProposal?'已按你的要求重新归类并完成回拼校验，确认后可直接采用。'
            : ready?'核对代表结构后，可一次采用选中的类别。'
            : applied?'可展开查看批量处理采用的切口。':'本次没有生成可采用的类别。'}</p>
          {!!(customProposal?customProposal.skipped_families:report.skipped_families)&&<p>
            {customProposal?customProposal.skipped_families:report.skipped_families} 个候选类别超出模型输入上限，未参与本次归类。
          </p>}
        </div>
      </div>
      {!!activeAssigned&&<span className="chain-review-count">
        <strong>{activeAssigned}</strong> 条{activeClasses.length>0&&<> · {activeClasses.length} 类</>}
      </span>}
    </div>
    {customProposal?.repair_preview?.can_apply===false&&<p role="alert" className="field-error">
      {customProposal.repair_preview.reason || '整批预检未通过，不能直接采用此归类，可调整要求或改用手动选切法。'}
    </p>}
    {activeClasses.length>0&&(applied&&!customProposal
      ? <details className="chain-applied-details"><summary>查看类别和代表结构</summary>{classList}</details>
      : classList)}
    {((ready&&onApply)||customProposal||showAdjustTrigger||(applied&&onEditLinked))&&<div className="chain-review-actions">
      <div className="chain-review-actions-left">
        {(ready||customProposal)&&<small>已选 {selected.length} 类，共 {count} 条</small>}
        {showAdjustTrigger&&<button type="button" className="text-button" disabled={busy||reclassifying}
          onClick={()=>setAdjustOpen(open=>!open)}>
          {adjustOpen?'收起调整':'分法不合适？调整分法'}
        </button>}
        {customProposal&&<button type="button" className="text-button" disabled={busy||reclassifying}
          onClick={()=>{setCustomProposal(null);setSkipped([]);setError('')}}>
          返回默认建议
        </button>}
        {applied&&!customProposal&&onEditLinked&&<button type="button" className="text-button" disabled={busy}
          onClick={()=>onEditLinked(report.group)}>
          重新调整切法
        </button>}
      </div>
      {(ready||customProposal)&&(onApply||onSaveRepair)&&<button type="button" className="button primary small"
        disabled={busy||reclassifying||!count||!canApply} onClick={apply}>
        {busy?'正在保存…':'采用建议并重算'}
      </button>}
    </div>}
    {adjustOpen&&<div className="chain-adjust-panel" role="region" aria-label="调整 AI 归类分法">
      {splitPath&&onSaveRepair&&<div className="chain-adjust-row">
        <input type="text" aria-label="串联变量归属要求" value={instruction} maxLength={300}
          disabled={busy||reclassifying}
          placeholder="写一句你的分法，如：靠近母核的苯环留在 R1，连接基归 R2"
          onChange={event=>setInstruction(event.target.value)}
          onKeyDown={event=>{if (event.key==='Enter'&&instruction.trim()&&!busy&&!reclassifying) {event.preventDefault();reclassify()}}}/>
        <button type="button" className="button secondary small"
          disabled={busy||reclassifying||!instruction.trim()} onClick={reclassify}>
          {reclassifying?'正在重新归类…':'按要求重新归类'}
        </button>
      </div>}
      {onEditLinked&&<div className="chain-adjust-manual">
        <span className="muted">也可以完全不用 AI，自己挑 1 个代表分子的切口并批量套用到同类分子：</span>
        <button type="button" className="button secondary small" disabled={busy||reclassifying}
          onClick={()=>onEditLinked(report.group)}>
          不用 AI，手动选切法
        </button>
      </div>}
    </div>}
    {error&&<p role="alert" className="field-error">{error}</p>}
  </section>
}

function FragmentDialog({ fragment, onClose, onRemoveSplit }) {
  const [removing, setRemoving] = useState(false)
  const [error, setError] = useState('')
  const endpoints = fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')
  const subSiteLabel = fragment.sub_parent_variable || siteName(fragment.sub_site, fragment.site_labels)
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

export default function Stage1ClaimPreview({ draft, version, outcome, source, selectedGroup, onSelectGroup, onLocate,
                                             onEditFigure, onEditLinked, linkedSplitPath, onRemoveSplit, wordPath, schemeLabel,
                                             comparing, totalCheck, alignment, chainAiJob, chainReport, onApplyChain,
                                             onSaveChainRepair, onToggleLimits, limitsBusy, limitsEnabled, issueCount = 0, onJumpToIssues }) {
  const [fragment, setFragment] = useState(null)
  const [removingSplitId, setRemovingSplitId] = useState(null)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const assigning = ['queued','running'].includes(chainAiJob?.status)
  const wordReady = version.job.status === 'done'&&!assigning
  const positionReview = (totalCheck || alignment) && alignment?.status !== 'consistent'
  const verified = totalCheck?.verified ?? outcome?.verified_ids.length
  const validation = (totalCheck || outcome)?.validation
  const scope = (totalCheck || outcome)?.draft_scope
  const figures = new Map(draft.fragments.map(item=>[item.label,item]))
  const fixed = [...new Map(draft.body.flatMap(block=>block.figures || []).map(item=>[item.group,item])).values()]
  const subDefinitions = draft.sub_definitions || []
  const pendingLinked = [...new Map(draft.body.filter(block=>block.kind==='formula' && block.linked_r_pending)
    .map(block=>[block.group,block])).values()]
  const auditIssues = draft.text_audit?.issues || []
  const reviewCard = pendingLinked.length>0 || auditIssues.length>0 || positionReview
  const coverageText = verified!=null ? `回拼一致 ${verified} / ${source?.records.length??'—'}` : ''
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

  function editFigure(item, isFragment = false, location = undefined, initialMode = 'replace') {
    if (onEditFigure && !location?.read_only) onEditFigure(item, isFragment, location, initialMode)
    else if (isFragment) setFragment(item)
  }

  async function removeSplit(split) {
    if (!onRemoveSplit || removingSplitId) return
    setRemovingSplitId(split.id)
    try { await onRemoveSplit(split) }
    finally { setRemovingSplitId(null) }
  }

  function renderTextSegment(text, textFragments, location, keyPrefix) {
    const keys = textFragments ? Object.keys(textFragments) : []
    if (!keys.length || !text) return formatPatentText(text, keyPrefix)
    const escaped = [...keys].sort((a, b) => b.length - a.length).map(item => item.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    const pattern = new RegExp(`(?<=选自|为|、|或|（|，)(${escaped.join('|')})(?=、|或|。|，|）|；|$)`, 'g')
    const nodes = []
    let cursor = 0
    for (const match of text.matchAll(pattern)) {
      const start = match.index
      const name = match[1]
      if (start > cursor) {
        nodes.push(<React.Fragment key={`${keyPrefix}-t-${cursor}`}>{formatPatentText(text.slice(cursor, start), `${keyPrefix}-t-${cursor}`)}</React.Fragment>)
      }
      const frag = textFragments[name]
      nodes.push(<button type="button" className="draft-text-fragment" key={`${keyPrefix}-${start}`}
        data-text-fragment={name}
        title={(onEditFigure ? '点击编辑 ' : '点击查看 ') + name}
        onClick={() => editFigure(frag, true, location)}>{formatPatentText(name, `${keyPrefix}-f-${start}`)}</button>)
      cursor = start + name.length
    }
    if (!nodes.length) return formatPatentText(text, keyPrefix)
    if (cursor < text.length) {
      nodes.push(<React.Fragment key={`${keyPrefix}-t-${cursor}`}>{formatPatentText(text.slice(cursor), `${keyPrefix}-t-${cursor}`)}</React.Fragment>)
    }
    return nodes
  }

  function definition(block) {
    const location = block.fragment_edit
    if (!block.display_parts) return renderTextSegment(block.text, block.text_fragments, location, 'plain')
    return block.display_parts.map((part, index)=>'text' in part
      ? <React.Fragment key={index}>{renderTextSegment(part.text, block.text_fragments, location, `part-${index}`)}</React.Fragment>
      : <span className={'draft-structure-options'+(part.multiline?' multiline':'')} key={index}>
        {part.structures.map(({label,separator}, option)=>{
          const fragment = {...figures.get(label), ...block.fragment_sources?.[label]}
          const description = location?.split_id
            ? location.template_label === label
              ? `${location.site_label} 子位点骨架结构式`
              : `${location.variables.join('、')} 的取值结构式`
            : location?.linked_site
              ? `${location.site_label} 相连变量的取值结构式`
              : fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')+'的片段结构式'
          const nestedValue = location?.split_id && label !== location.template_label
          const canSplit = Boolean(onEditFigure && !location?.read_only &&
            ((!location?.linked_site && !location?.split_id) || nestedValue) &&
            fragment.sites?.length === 1)
          return <span className={'draft-structure-option' + (canSplit ? ' splittable' : '')} key={option}>
            <span className="draft-structure-wrap">
              <button type="button" className="draft-structure-button" data-fragment={label} data-size={fragment.size}
                aria-label={(onEditFigure?'编辑':'查看')+description} onClick={()=>editFigure(fragment,true,location)}>
                <img src={structureUrl(fragment.smiles, null, true, 0, true)} alt={description} loading="lazy"/>
              </button>
              {canSplit && <button type="button" className="draft-structure-split-btn"
                title={nestedValue ? '继续嵌套拆分为下一级子 R 位' : '将此取代基拆分为子 R 位并批量归类同组片段'}
                onClick={()=>editFigure(fragment, true, location, 'split')}>
                {nestedValue ? '嵌套再拆' : '拆子位点'}
              </button>}
            </span>
            {separator&&<span>{separator}</span>}
          </span>
        })}
      </span>)
  }

  return <section className="draft-preview draft-document" aria-labelledby="stage1-word-heading">
    <div className="draft-document-head">
      <h3 id="stage1-word-heading"><FileText size={18}/>{comparing&&schemeLabel?schemeLabel+' · 基础权利要求草稿':'基础马库什权利要求草稿'}</h3>
      {wordReady&&<div className="title-actions"><a className="button secondary small" href={wordUrl.pathname+wordUrl.search}
        aria-disabled={exporting||undefined} onClick={exportSchemeWord}>
        <Download size={16}/>{exporting?'正在导出…':'导出方案 Word'}
      </a></div>}
    </div>
    {exportError&&<p className="field-error" role="alert">{exportError}</p>}
    <p className="draft-scope-note">{onEditFigure
      ? '点击片段图可修改结构，悬停可拆子位点。'
      : '点击片段图可查看结构及对应编号。'}</p>
    {validation&&(()=>{
      const failedChecks=Object.entries(validation.checks||{}).filter(([,ok])=>!ok)
      const needsLimits=Boolean(onToggleLimits&&!limitsEnabled&&(scope?.extra_examples?.length>0||validation.status==='expanded'||(validation.status==='partial'&&!issueCount)))
      const canUnsetLimits=Boolean(onToggleLimits&&limitsEnabled)
      const allClean=failedChecks.length===0&&validation.status==='verified'&&!issueCount
      return <div className={'stage1-action-banner status-'+(validation.status||'pending')+(allClean?' compact':'')} role="region" aria-label="第一步核验与快捷操作">
        <div className="stage1-checks-row">
          {allClean
            ? <span className="stage1-clean-summary"><i aria-hidden="true">✓</i>全部核验通过{coverageText?` · ${coverageText}`:''}</span>
            : <>
                {failedChecks.map(([key])=>
                  <span key={key} className="check-pill warn">
                    <i>!</i>{checkNames[key]||key}待核对
                  </span>)}
                {!failedChecks.length&&<span className="check-pill ok"><i>✓</i>{checkStatus[validation.status]||'核验完成'}</span>}
              </>}
        </div>
        {(needsLimits||canUnsetLimits||(issueCount>0&&onJumpToIssues))&&<div className="stage1-quick-actions">
          {needsLimits&&
            <button type="button" className="button primary small" disabled={limitsBusy}
              onClick={()=>onToggleLimits(true)}>
              {limitsBusy?'正在写入…':'一键写入关联限定（消除额外结构）'}
            </button>}
          {canUnsetLimits&&
            <button type="button" className="text-button" disabled={limitsBusy}
              onClick={()=>onToggleLimits(false)}>
              {limitsBusy?'处理中…':'取消关联限定'}
            </button>}
          {issueCount>0&&onJumpToIssues&&
            <button type="button" className="button secondary small" onClick={onJumpToIssues}>
              处理待确认分子（{issueCount}）
            </button>}
        </div>}
      </div>
    })()}
    {assigning&&<GenerationProgress job={chainAiJob}/>}
    {!assigning&&chainReport&&<LinkedChainReport key={chainReport.job_id+chainReport.status} report={chainReport}
      structure={draft.structures[chainReport.group]} onApply={onApplyChain}
      splitPath={linkedSplitPath} onSaveRepair={onSaveChainRepair} onEditLinked={onEditLinked}/>}
    {(validation||scope)&&<div className="stage1-meta-bar">
      {validation&&<IntegrityReport report={validation} onLocate={onLocate}/>}
      {scope&&<DraftScope scope={scope} inputCount={source?.records.length??'—'}/>}
    </div>}
    {!assigning&&reviewCard&&<section className="draft-review-card" aria-label="草稿待核对">
      <div className="draft-review-meta">
        {!pendingLinked.length&&auditIssues.length>0&&<strong>成文待核对</strong>}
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
      {!!fixed.length&&<select className="draft-fixed-select" aria-label="查看固定结构" value={fixed.some(item=>item.group===selectedGroup)?selectedGroup:''}
        onChange={event=>onSelectGroup(event.target.value||null)}>
        <option value="">查看固定结构（{fixed.length} 个）</option>
        {fixed.map(item=><option key={item.group} value={item.group}>{item.label}</option>)}
      </select>}
    </div>
    {fragment&&<FragmentDialog fragment={fragment} onClose={()=>setFragment(null)} onRemoveSplit={onRemoveSplit}/>}
  </section>
}

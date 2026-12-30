import DraftFindings from './DraftFindings'
import { downloadWordFile } from '../../services/wordDownload'
import { checkSummary } from '../../app/workspaceStatus'
import React, { useEffect, useImperativeHandle, useRef, useState } from 'react'
import { ChevronDown, Download, FileText } from 'lucide-react'
import { structureUrl } from '../../services/api'
import { ActionStatus, Mol, formatPatentText } from '../../components/WorkbenchUi'
import CombinationMatrix, { matrixData } from './CombinationMatrix'
import '../../styles/revisionReview.css'
import { siteName, AuditDetails, checkNames, assignmentGaps, IntegrityReport, FragmentDialog } from './ClaimEvidence'
import { LinkedReviewRow, LinkedChainReport } from './ClaimChain'
import { useScopeContinuation, DraftScope, LimitPreview } from './ClaimScope'

export default function Stage1ClaimPreview({ draft, version, outcome, source, selectedGroup, onSelectGroup, onLocate, navigationRef,
                                             onEditFigure, onEditLinked, linkedSplitPath, onRemoveSplit, wordPath, schemeLabel,
                                             comparing, totalCheck, alignment, chainAiJob, chainReport, onApplyChain,
                                             onSaveChainRepair, onToggleLimits, limitsPath, limitsBusy: editing, limitsEnabled,
                                             continuationPath, onScopeRefresh, onScopeRunning, issueCount = 0, coreGroups = [], onReviewCore, initialPanel = null, foldPaper=false, paperOpen=false }) {
  const [fragment, setFragment] = useState(null)
  const [removingSplitId, setRemovingSplitId] = useState(null)
  const [removeError, setRemoveError] = useState('')
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const [receipt, setReceipt] = useState('')
  const exportRequest = useRef(null)
  const documentHead = useRef(null)
  const inspector = useRef(null)
  const paperToggle = useRef(null)
  const [limitChange,setLimitChange]=useState(null)
  const assigning = ['queued','running'].includes(chainAiJob?.status)
  const progress = useScopeContinuation(continuationPath,version.stage1_assessment?.current?.result_digest,onScopeRefresh)
  useEffect(()=>{onScopeRunning?.(progress.running)},[onScopeRunning,progress.running])
  const limitsBusy = editing || progress.running
  const wordReady = Boolean(wordPath && version.job.status === 'done'&&!assigning&&!progress.running)
  const positionReview = (totalCheck || alignment) && (alignment?.status !== 'consistent' ||
    Boolean(alignment?.review_ids?.length || alignment?.unassessed_ids?.length))
  const {restored:verified,inputs:count}=checkSummary({records:source?.records,preview:totalCheck,outcome})
  const validation = (totalCheck || outcome)?.validation
  const scope = (totalCheck || outcome)?.draft_scope
  const assignmentGap = assignmentGaps(totalCheck || outcome)
  const groups=version.revision.data.groups || []
  const matrix=!totalCheck && groups.length===1 && matrixData(
    [{...groups[0],site_labels:draft.structures[groups[0].name]?.site_labels}],source?.records,scope)
  const figures = new Map(draft.fragments.map(item=>[item.label,item]))
  const fixed = [...new Map(draft.body.flatMap(block=>block.figures || []).map(item=>[item.group,item])).values()]
  const subDefinitions = draft.sub_definitions || []
  const reviewingChain=chainReport?.status==='ready'&&!!onApplyChain
  const pendingLinked = [...new Map(draft.body.filter(block=>block.kind==='formula' && block.linked_r_pending &&
    !(reviewingChain&&block.group===chainReport.group))
    .map(block=>[block.group,block])).values()]
  const local = draft.local_review
  const auditIssues = [...(draft.text_audit?.issues || [])]
  if (local?.count) auditIssues.push(`有 ${local.count} 处图文对照需要核对。`)
  const [panel,setPanel] = useState(initialPanel)
  function showInspector(key) {
    setPanel(key)
    requestAnimationFrame(()=>{
      const target = inspector.current
      if (!target) return
      const detail = target.querySelector('details.scope-details')
      if (detail) detail.open = true
      const start=target.closest('.wd-check')||target
      start.scrollIntoView({block:'start'})
      if(start!==target)start.querySelector('.wd-return')?.focus({preventScroll:true})
    })
  }
  useImperativeHandle(navigationRef,()=>({
    isPaperOpen() { return !!paperToggle.current?.open },
    showDocument() {
      setPanel(null)
      if(paperToggle.current)paperToggle.current.open=true
      requestAnimationFrame(()=>documentHead.current?.scrollIntoView({block:'start'}))
    },
    showScope() { if (scope) showInspector('scope') },
    showChecks() { showInspector('checks') },
  }),[scope])
  const [showAllActions,setShowAllActions] = useState(false)
  const coverageText = verified!=null ? `还原一致 ${verified} / ${count}` : ''
  const verifiedIds = (totalCheck || outcome)?.verified_ids
  const covered = scope && new Set(scope.covered_ids)
  const different = scope && verified!=null && (verified!==scope.covered_ids.length ||
    verifiedIds?.some(id=>!covered.has(id)))
  const expanded = Boolean(scope?.extra_count || scope?.extra_examples.length)
  const partial = scope && (!scope.complete || scope.work_limited)
  const allClean = validation?.status==='verified' && Object.values(validation.checks).every(Boolean) &&
    !issueCount && !assignmentGap && !positionReview && !auditIssues.length && !pendingLinked.length &&
    !validation.issues?.length && draft.text_audit?.ok && scope?.complete && !partial && !different && !expanded
  const reviewSignals = [
    positionReview && '取代基连接位置待确认',
    auditIssues.length>0 && `正文 ${auditIssues.length} 处`,
    assignmentGap,
    chainAiJob?.status==='failed' && '自动分配未完成',
    !totalCheck && outcome?.scope==='open' && '部分核算',
    !totalCheck && !!outcome?.extras?.length && `额外覆盖 ${outcome.extras.length} 条`,
  ].filter(Boolean)
  function panelButton(key, label, tone='', detail='') {
    return <button type="button" className={'review-toggle '+tone} aria-expanded={panel===key}
      aria-label={detail?label+' · '+detail:undefined}
      onClick={()=>setPanel(panel===key?null:key)}>
      {label}<ChevronDown size={14} aria-hidden="true"/>
    </button>
  }
  const wordUrl = new URL('/api'+wordPath, window.location.origin)
  // Only the saved revision itself can use its review. Derived previews have separate URLs.
  const reviewedDigest = version.stage1_assessment?.reviewed?.result_digest
  const confirmedWord = !version.manuscript?.edits && !totalCheck && !version.automatic_grouping &&
    wordPath?.endsWith('/revisions/'+version.revision.id+'/word') && version.revision.reviewed_at && !version.revision.reviewed_with_differences &&
    reviewedDigest && reviewedDigest===version.stage1_assessment?.current?.result_digest &&
    allClean && scope?.complete && draft.text_audit?.ok
  if(wordPath?.endsWith('/revisions/'+version.revision.id+'/word'))wordUrl.searchParams.set('system_only','true')
  wordUrl.searchParams.set('chemdraw', 'true')
  wordUrl.searchParams.set('image_fallback', 'true')

  useEffect(()=>{
    setExportError('')
    setReceipt('')
    setExporting(false)
    return ()=>{
      exportRequest.current?.abort()
      exportRequest.current=null
    }
  },[wordPath,confirmedWord,version.stage1_assessment?.current?.result_digest])

  async function exportSchemeWord(event) {
    event.preventDefault()
    if (!wordReady || exportRequest.current) return
    const controller = new AbortController()
    exportRequest.current = controller
    setExporting(true)
    setExportError('')
    setReceipt('')
    try {
      const format = await downloadWordFile(wordUrl, {
        signal:controller.signal, failure:'Word 导出失败，请稍后重试。',
      })
      if (controller.signal.aborted) return
      const label = format==='chemdraw' ? '已导出含 ChemDraw 对象的 Word' :
        format==='images' ? '已导出图片版 Word' : '已导出 Word，结构格式未返回'
      setReceipt(label+' · '+(confirmedWord?'已确认稿':'待核对稿'))
    } catch (error) { if (!controller.signal.aborted) setExportError(error.message) }
    finally {
      if (controller===exportRequest.current) {
        exportRequest.current = null
        setExporting(false)
      }
    }
  }

  function editFigure(item, isFragment = false, location = undefined, initialMode = 'replace') {
    if (onEditFigure && !location?.read_only) onEditFigure(item, isFragment, location, initialMode)
    else if (isFragment) setFragment(item)
  }

  async function removeSplit(split) {
    if (!onRemoveSplit || removingSplitId) return
    setRemovingSplitId(split.id);setRemoveError('')
    try { await onRemoveSplit(split) }
    catch (err) { if (err.name!=='AbortError') setRemoveError(err.message) }
    finally { setRemovingSplitId(null) }
  }

  function renderTextSegment(text, textFragments, location, keyPrefix) {
    const keys = textFragments ? Object.keys(textFragments) : []
    if (!keys.length || !text) return formatPatentText(text, keyPrefix)
    const escaped = [...keys].sort((a, b) => b.length - a.length).map(item => item.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    const pattern = new RegExp(
      `(?<=选自|为|、|或|（|，)(${escaped.join('|')})(?=、|或|。|，|（|）|；|$)`,
      'g',
    )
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
                title={nestedValue ? '继续嵌套拆分为下一级子 R 位' : '将此取代基进一步拆分取代基并批量归类同组片段'}
                onClick={()=>editFigure(fragment, true, location, 'split')}>
                {nestedValue ? '嵌套再拆' : '拆子位点'}
              </button>}
            </span>
            {separator&&<span>{separator}</span>}
          </span>
        })}
      </span>)
  }

  const paper=<div className="draft-paper">
      {draft.body.map((block,index)=>{
        if (block.kind==='text') return <p className={'draft-line '+block.role} key={index}>{definition(block)}</p>
        if (block.kind==='formula') return <figure className="draft-formula" key={index}>
          <Mol smiles={block.smiles} xSites={block.x_sites} monochrome alt={block.label+'结构式'}
            onEdit={onEditFigure ? ()=>editFigure(block) : undefined} editLabel={'编辑结构 '+block.label}/>
          <figcaption>
            {onSelectGroup?<button type="button" className={'chip '+(selectedGroup===block.group?'selected':'')}
              aria-pressed={selectedGroup===block.group} onClick={()=>onSelectGroup(block.group)}>{block.label}</button>:block.label}
            {block.linked_r&&!block.linked_r_pending&&onEditLinked&&<button type="button" className="button secondary small"
              onClick={()=>onEditLinked(block.group)}>{block.linked_chain&&block.linked_sites.length===2 ? '调整取代基拆分位置' : '检查相连取代基的拆分'}</button>}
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
      {!!fixed.length&&onSelectGroup&&<select className="draft-fixed-select" aria-label="查看固定结构" value={fixed.some(item=>item.group===selectedGroup)?selectedGroup:''}
        onChange={event=>onSelectGroup(event.target.value||null)}>
        <option value="">查看固定结构（{fixed.length} 个）</option>
        {fixed.map(item=><option key={item.group} value={item.group}>{item.label}</option>)}
      </select>}
    </div>

  const checkList=<div className="chips">{Object.entries(validation?.checks||{}).map(([key,ok])=>{
        const gap = key==='assignments' ? assignmentGap : key==='reference' && alignment?.unassessed_ids?.length ?
          '未评估 '+alignment.unassessed_ids.length+' 条' : ''
        return <span key={key} className={'chip'+(ok&&!gap?'':' warn')}>
          {checkNames[key]||key} · {gap ? (ok ? gap : '待核对，'+gap) : ok?'通过':'待核对'}
        </span>
      })}</div>
  return <section className="draft-preview draft-document" aria-label="基础权利要求草稿">
    <div className="draft-document-head" ref={documentHead}>
      <div className="draft-heading">
        <h3><FileText size={18}/>{comparing&&schemeLabel?schemeLabel+' · 基础权利要求草稿':'基础马库什权利要求草稿'}</h3>
        {!!reviewSignals.length&&<p>{reviewSignals.join(' · ')}</p>}
      </div>
      <div className="draft-tools">
        {(validation||auditIssues.length>0||reviewSignals.length>0)&&panelButton('checks',
          allClean?(confirmedWord?'结构核验通过 · 已人工确认':!version.revision.reviewed_at?'结构核验通过 · 待人工确认':'结构核验通过 · 查看复核记录'):reviewSignals.length||validation?.status==='expanded'?'核验详情':'核验待处理',
          allClean?'passed':'attention',reviewSignals.join(' · '))}
        {scope&&panelButton('scope','权利要求覆盖范围',
          (partial||different||expanded)?'attention':'')}
        {validation&&panelButton('trace','取代基来源')}
      </div>
      {wordReady&&<div className="title-actions"><a className="button secondary small" href={wordUrl.pathname+wordUrl.search}
        aria-disabled={exporting||undefined} onClick={exportSchemeWord} draggable={false}
        onAuxClick={event=>{if(event.button===1)exportSchemeWord(event)}} onContextMenu={event=>event.preventDefault()}>
        <Download size={16}/>{exporting?'正在导出…':version.manuscript?.edits?'仅导出系统稿（不含人工文字）':confirmedWord?'导出已确认稿 Word':'导出待核对稿 Word'}
      </a></div>}
    </div>
    {exporting&&<ActionStatus floating>正在生成 Word 文档…</ActionStatus>}
    {exportError&&<p className="field-error" role="alert">{exportError}</p>}
    {receipt&&<p className="word-receipt" role="status">{receipt}</p>}
    {panel==='checks'&&<section ref={inspector} className="draft-inspector" aria-label="核验详情">
      {(!foldPaper||!allClean)&&<div className="draft-check-counts">
        <strong>{coverageText}</strong>
        {scope&&<strong>系统正文覆盖 {scope.covered_ids.length} / {count}</strong>}
        {different&&verified===scope.covered_ids.length&&<span>数量相同，命中的编号不同。</span>}
      </div>}
      {foldPaper&&allClean&&!alignment?.unassessed_ids?.length?
        <details className="draft-passed"><summary>查看逐项核验结果</summary>{checkList}</details>:checkList}
      {(!foldPaper||!allClean||!!version.revision.reviewed_at&&!confirmedWord)&&<p className="muted">{confirmedWord?'本次核验已由人工确认。':version.revision.reviewed_at&&!totalCheck&&!version.automatic_grouping?
        '此版有复核记录，仍请核对差异或复核依据。':'请核对切分位置和保护范围。'}</p>}
      {positionReview&&<p className="muted">取代基连接位置待确认，请核对上方通式与原图的连接位点。</p>}
      {chainAiJob?.status==='failed'&&<p className="field-error">本次自动分配未完成，请查看待处理分组。</p>}
      {auditIssues.length>0&&<AuditDetails issues={auditIssues}/>}
      <DraftFindings report={local} expanded/>
      {local?.skipped>0&&<p>有 {local.skipped} 项涉及特殊变量或连接方式，取值需结合原有专项核对结果确认。</p>}
      {!foldPaper&&<p className="muted">{onEditFigure?'点击片段图可修改结构，悬停可拆子位点。':'点击片段图可查看结构及对应编号。'}</p>}
    </section>}
    {panel==='trace'&&validation&&<section className="draft-inspector" aria-label="取代基来源">
      <IntegrityReport report={validation} onLocate={onLocate&&((id,line,atoms)=>onLocate(id,line,atoms,'取代基来源'))}/>
    </section>}
    {panel==='scope'&&scope&&<section ref={inspector} className="draft-inspector" aria-label="权利要求覆盖范围">
      {different&&<strong>{coverageText} · {partial?'部分分子尚未核验':'分子还原与草稿覆盖结果不同'}</strong>}
      {continuationPath&&<div className="scope-continuation">
        <p>续算保留当前定义，进度自动保存。</p>
        <button type="button" className="button secondary small"
          disabled={progress.running?progress.pausing:editing||exporting}
          onClick={progress.running?progress.pause:progress.start}>
          {progress.running?(progress.pausing?'本段结束后暂停':'暂停核算'):'继续核算权利要求覆盖范围'}
        </button>
        {progress.running&&<span role="status"> 正在核算… {progress.message}</span>}
      </div>}
      {progress.error&&<p role="alert" className="field-error">{progress.error}</p>}
      {!progress.running&&<DraftScope scope={scope} drawing={(totalCheck||outcome)?.drawing_summary} inputCount={count} records={source?.records} expanded>
        {matrix&&<CombinationMatrix data={matrix} {...{scope,limitsEnabled,limitsBusy}}
          onLocate={onLocate&&((id,line,atoms)=>onLocate(id,line,atoms,'组合'))}
          onToggleLimits={onToggleLimits ? setLimitChange : undefined}/>}
        {onToggleLimits&&(limitsEnabled||(!matrix?.canLimit&&expanded))&&
          <button type="button" className="button secondary small" disabled={limitsBusy}
            onClick={()=>setLimitChange(!limitsEnabled)}>
            {limitsEnabled?'取消取代基组合限制':'预览按已列组合收窄范围'}
          </button>}
      </DraftScope>}
    </section>}
    {!assigning&&(coreGroups.length>0||pendingLinked.length>0)&&(()=>{
      const batchItems=[
        ...coreGroups.map(item=>({kind:'core',key:'core:'+item.key,item})),
        ...pendingLinked.map(block=>({kind:'linked',key:'linked:'+block.group,block})),
      ]
      const limit=2
      const visible=showAllActions?batchItems:batchItems.slice(0,limit)
      const hiddenCount=batchItems.length-visible.length
      return <section className="draft-batch-actions" aria-label={coreGroups.length&&!pendingLinked.length?'母核与变量处理':!coreGroups.length?'相连变量处理':'待处理分组'}>
        {visible.map(entry=>entry.kind==='core'
          ? <div key={entry.key} className="draft-review-row">
              <div><strong>{entry.item.reason} · {entry.item.rows.length} 条</strong>
                {groups.length>1&&<span>{entry.item.name}</span>}</div>
              {onReviewCore&&<button type="button" className="button primary small" onClick={()=>onReviewCore(entry.item)}>核对母核与变量</button>}
            </div>
          : <LinkedReviewRow key={entry.key} block={entry.block} splitPath={linkedSplitPath} onEdit={onEditLinked}/>)}
        {batchItems.length>limit&&<div className="draft-review-more">
          <button type="button" className="text-button" aria-expanded={showAllActions}
            onClick={()=>setShowAllActions(!showAllActions)}>
            {showAllActions?'收起其余待处理分组':`另有 ${hiddenCount} 组待处理`}
            <ChevronDown size={14} aria-hidden="true"/>
          </button>
        </div>}
      </section>
    })()}

    {!assigning&&chainReport&&<LinkedChainReport key={chainReport.job_id+chainReport.status} report={chainReport}
      structure={draft.structures[chainReport.group]} onApply={onApplyChain}
      splitPath={linkedSplitPath} onSaveRepair={onSaveChainRepair} onEditLinked={onEditLinked} onLocate={onLocate}/>}
    {limitChange!==null&&onToggleLimits&&<LimitPreview key={limitsPath+':'+limitChange} path={limitsPath} enable={limitChange}
      before={scope} total={source?.records.length??'—'} busy={limitsBusy}
      onSave={onToggleLimits} onClose={()=>setLimitChange(null)}/>}
    {subDefinitions.length>0&&<div className="draft-sub-definitions" aria-label="已拆分的子 R 位">
      <strong>已拆分的子 R 位：</strong>
      {removeError&&<p role="alert" className="field-error">{removeError}</p>}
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
    {foldPaper?<details ref={paperToggle} open={paperOpen} className="draft-paper-fold">
      <summary>查看完整系统稿</summary>
      {onEditFigure&&<p className="muted">点片段图编辑，悬停可拆子位点。</p>}
      {paper}
    </details>:paper}
    {fragment&&<FragmentDialog fragment={fragment} onClose={()=>setFragment(null)} onRemoveSplit={onRemoveSplit}/>}
  </section>
}

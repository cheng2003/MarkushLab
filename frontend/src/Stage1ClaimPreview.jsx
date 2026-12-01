import React, { useState } from 'react'
import { Download, FileText } from 'lucide-react'
import { shortId, structureUrl } from './api'
import { Badge, Modal, Mol } from './common'

function siteName(site, siteLabels) {
  return siteLabels?.[String(site)] || `R${site}`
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

export default function Stage1ClaimPreview({ draft, version, outcome, source, selectedGroup, onSelectGroup,
                                             onEditFigure, onEditLinked, onRemoveSplit, wordPath, schemeLabel, comparing, totalCheck, positionReview }) {
  const [fragment, setFragment] = useState(null)
  const [removingSplitId, setRemovingSplitId] = useState(null)
  const wordReady = version.job.status === 'done'
  const exact = Boolean(totalCheck || outcome?.exact)
  const needsReview = !exact || !draft.text_audit?.ok || positionReview
  const coverageLabel = exact ? '精确覆盖' : outcome?.scope==='open' ? '部分核算' :
    outcome ? '待核对差异' : version.job.progress
  const verified = totalCheck?.verified ?? outcome?.verified_ids.length
  const figures = new Map(draft.fragments.map(item=>[item.label,item]))
  const fixed = [...new Map(draft.body.flatMap(block=>block.figures || []).map(item=>[item.group,item])).values()]
  const subDefinitions = draft.sub_definitions || []
  const pendingLinked = draft.body.filter(block=>block.kind==='formula' && block.linked_r && block.linked_r_pending)

  function editFigure(item, isFragment = false) {
    if (isFragment&&(item.linked_value || item.sub_role)) setFragment(item)
    else if (onEditFigure) onEditFigure(item, isFragment)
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
          const editable = Boolean(onEditFigure && !fragment.linked_value && !fragment.sub_role)
          const description = fragment.sub_role === 'template'
            ? `${siteName(fragment.sub_site, fragment.site_labels)} 子位点骨架结构式`
            : fragment.sub_role === 'value'
              ? `${(fragment.sub_variables || []).join('、')} 的取值结构式`
              : fragment.linked_value ? '相连变量的取值结构式' : fragment.sites.map(site=>siteName(site, fragment.site_labels)).join('、')+'的片段结构式'
          return <span className="draft-structure-option" key={option}>
            <button type="button" className="draft-structure-button" data-fragment={label} data-size={fragment.size}
              aria-label={(editable?'编辑':'查看')+description} onClick={()=>editFigure(fragment,true)}>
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
          {wordReady&&needsReview&&<Badge tone="warn">待核对稿</Badge>}
          <Badge tone={exact?'good':'warn'}>{coverageLabel}</Badge>
          {draft.text_audit&&<Badge tone={draft.text_audit.ok?'good':'warn'}>{draft.text_audit.ok?'成文核对通过':'成文待核对'}</Badge>}
          {!totalCheck&&<code>{shortId(version.revision.id)}</code>}
          {verified!=null&&<small className="claim-scope">回拼一致 {verified} / {source?.records.length??'—'}</small>}
        </div>
      </div>
      {wordReady&&<div className="title-actions">
        <a className="button secondary small" href={'/api'+wordPath}><Download size={16}/>{comparing?'导出当前方案 Word':'导出 Word'}</a>
      </div>}
    </div>
    <p className="draft-scope-note">正文按位点列举片段。点击任意具体片段图可修改结构，或选择「拆分为子 R 位」将大基团批量拆成专利层级定义。</p>
    {pendingLinked.length>0&&onEditLinked&&pendingLinked.map(block=><div className="linked-r-action-banner" key={block.group} role="status">
      <div>
        <strong>下一步：拆开 {block.linked_sites?.join('—') || '相连 R 位'} 并重写权利要求草稿</strong>
        <p>你已在 {block.label} 中将 {block.linked_sites?.join(' 与 ') || '两个 R 位'} 相连。点击右侧按钮选好切分位置，保存后整份草稿会自动按位点重写，保留其他 R 位并新增 {block.linked_sites?.slice(1).join('、') || '新 R 位'} 段落。</p>
      </div>
      <button type="button" className="button primary small" onClick={()=>onEditLinked(block.group)}>
        拆开 {block.linked_sites?.join('—') || '相连 R 位'}
      </button>
    </div>)}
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
      {draft.text_audit?.issues.map(issue=><p className="draft-audit-issue" key={issue}>{issue}</p>)}
      {draft.body.map((block,index)=>{
        if (block.kind==='text') return <p className={'draft-line '+block.role} key={index}>{definition(block)}</p>
        if (block.kind==='formula') return <figure className="draft-formula" key={index}>
          <Mol smiles={block.smiles} xSites={block.x_sites} monochrome alt={block.label+'结构式'}
            onEdit={onEditFigure ? ()=>editFigure(block) : undefined} editLabel={'编辑结构 '+block.label}/>
          <figcaption>
            <button type="button" className={'chip '+(selectedGroup===block.group?'selected':'')}
              aria-pressed={selectedGroup===block.group} onClick={()=>onSelectGroup(block.group)}>{block.label}</button>
            {block.linked_r&&onEditLinked&&<button type="button" className="button secondary small"
              onClick={()=>onEditLinked(block.group)}>{block.linked_r_pending ? '设置相连 R 位' : '调整切分位置'}</button>}
            {block.linked_r&&block.linked_sites?.length>0&&<small className="muted linked-r-inline-note">
              {block.linked_r_pending
                ? `（通式中 ${block.linked_sites.join('—')} 直接相连，点击按钮可按图示拆分）`
                : `（已自动拆分 ${block.linked_sites.join('—')}，不满意切口时可点此调整）`}
            </small>}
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
      {!!draft.fragments.length&&<details className="draft-fragment-inputs">
        <summary>片段与原始分子对照</summary>
        <ul className="draft-fragment-sources">{draft.fragments.map(item=><li key={item.label}>
          <button type="button" className="text-button" onClick={()=>editFigure(item,true)}>{item.label}</button>
          <span>{item.input_ids?.join('、') || '无对应输入编号'}</span>
        </li>)}</ul>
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

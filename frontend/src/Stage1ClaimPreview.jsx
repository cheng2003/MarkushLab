import React, { useState } from 'react'
import { Download, FileText } from 'lucide-react'
import { shortId, structureUrl } from './api'
import { Badge, Modal, Mol } from './common'

function FragmentDialog({ fragment, onClose }) {
  const endpoints = fragment.sites.map(site=>`R${site}`).join('、')
  return <Modal title={fragment.label} onClose={onClose}>
    <div className="dialog-form">
      <Mol smiles={fragment.smiles} monochrome substituent alt={fragment.label+'结构'}/>
      {fragment.linked_value ? <p className="muted">各波浪线端接到哪里，见正文该取值旁的说明。</p> : fragment.sites.length>1 ?
        <p className="muted">图中波浪线端自左至右依次连接 {(fragment.end_order || fragment.sites).map(site=>`R${site}`).join('、')}。</p> :
        <p className="muted">波浪线处接回 {endpoints || '对应 R 位'}。</p>}
      <FragmentInputs fragment={fragment}/>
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
                                             onEditFigure, onEditLinked, wordPath, schemeLabel, comparing, totalCheck, positionReview }) {
  const [fragment, setFragment] = useState(null)
  const wordReady = version.job.status === 'done'
  const exact = Boolean(totalCheck || outcome?.exact)
  const needsReview = !exact || !draft.text_audit?.ok || positionReview
  const coverageLabel = exact ? '精确覆盖' : outcome?.scope==='open' ? '部分核算' :
    outcome ? '待核对差异' : version.job.progress
  const verified = totalCheck?.verified ?? outcome?.verified_ids.length
  const figures = new Map(draft.fragments.map(item=>[item.label,item]))
  const fixed = [...new Map(draft.body.flatMap(block=>block.figures || []).map(item=>[item.group,item])).values()]

  function editFigure(item, isFragment = false) {
    if (isFragment&&item.linked_value) setFragment(item)
    else if (onEditFigure) onEditFigure(item, isFragment)
    else if (isFragment) setFragment(item)
  }

  function definition(block) {
    if (!block.display_parts) return block.text
    return block.display_parts.map((part, index)=>'text' in part ? part.text :
      <span className={'draft-structure-options'+(part.multiline?' multiline':'')} key={index}>
        {part.structures.map(({label,separator}, option)=>{
          const fragment = figures.get(label)
          const description = fragment.linked_value ? '相连 R 位的取值结构式' : fragment.sites.map(site=>`R${site}`).join('、')+'的片段结构式'
          return <span className="draft-structure-option" key={option}>
            <button type="button" className="draft-structure-button" data-fragment={label} data-size={fragment.size}
              aria-label={(onEditFigure&&!fragment.linked_value?'编辑':'查看')+description} onClick={()=>editFigure(fragment,true)}>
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
    <p className="draft-scope-note">正文按位点列举片段。回拼与覆盖数量依据已记录的结构，位点搭配范围待 IP 复核。</p>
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
              onClick={()=>onEditLinked(block.group)}>设置相连 R 位</button>}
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
    {fragment&&<FragmentDialog fragment={fragment} onClose={()=>setFragment(null)}/>}
  </section>
}

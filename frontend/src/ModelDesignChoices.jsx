import React, { useState } from 'react'
import { structureUrl } from './api'
import { Modal, Mol } from './common'
import './FormulaDesigns.css'

export default function ModelDesignChoices({result,onPreview,onEdit,disabled}) {
  const [zoom,setZoom] = useState(null)
  const {local,rejected,equivalent} = result.assessment || {}
  const options = result.designs || []
  if (!options.length) return null
  return <section className="panel design-area" aria-label="比较模型画法">
    <div className="design-tools">
      <strong>WorkBuddy 建议 · {options.length} 种画法</strong>
      <span className="design-facts">逐条回拼与成文范围由本机核对
        {rejected>0&&' · 未通过 '+rejected+' 种'}{equivalent>0&&' · 已合并等价画法 '+equivalent+' 种'}</span>
    </div>
    {local&&<div className="design-facts">模型根据数量摘要建议比较原试算中固定 {local.fixed} 个重原子、
      {local.variables} 个变量的画法，重点是{local.focus}。</div>}
    <div className="design-grid">
      {options.map(({id,summary:s})=><article className="design-item" key={id} aria-label={s.title}>
        <div className="design-figures">
          <button type="button" aria-label={'放大'+s.title} onClick={()=>setZoom(s)}>
            <img loading="lazy" src={structureUrl(s.cores[0],null,true,s.x_sites[0])} alt={s.title+'结构图'}/>
          </button>
        </div>
        <div>
          <strong>{s.title}{s.strategy&&' · '+s.strategy}</strong>
          {s.caution&&<div className="design-facts">模型提醒 · {s.caution}</div>}
          <div className="design-facts">回拼 {s.verified}/{s.total}（{Math.round(100*s.verified/s.total)}%）· 未覆盖 {s.total-s.verified}
            <br/>固定重原子 {s.fixed_atoms[0]} · 变量 {s.variables}
            {s.largest_ring>0&&' · 最大环至少 '+s.largest_ring+' 元'} · 最大片段 {s.max_fragment} 个重原子</div>
          {s.blocked?<div className="design-risk">{s.blocked}</div>:
            s.clean?<div className="design-pass">本机位置及成文核验通过</div>:
              <div className="design-risk">{s.risks.join(' ')} {s.observed_preview?'自由组合仅供预览。':'此方案仅供预览。'}</div>}
          {s.observed_preview&&!s.blocked&&<div className="design-facts">按实测组合限定后无额外结构，采用会收窄范围。</div>}
          {s.flagged_ids?.length>0&&<details className="design-ids">
            <summary>核对 {s.flagged_ids.length} 个编号</summary>{s.flagged_ids.join('、')}
          </details>}
        </div>
        <div className="design-actions">
          <button className="text-button" type="button" disabled={disabled} onClick={()=>onPreview(id)}>预览草稿</button>
          {s.observed_preview&&!s.blocked&&<button className="text-button" type="button" disabled={disabled}
            onClick={()=>onPreview(s.observed_preview)}>按实测组合预览</button>}
          {onEdit&&!s.blocked&&<button className="text-button" type="button" disabled={disabled}
            onClick={()=>onEdit(s)}>在图上调整</button>}
        </div>
      </article>)}
    </div>
    {zoom&&<Modal title={zoom.title} wide onClose={()=>setZoom(null)}>
      <div className="scheme-original"><Mol monochrome smiles={zoom.cores[0]} xSites={zoom.x_sites[0]} alt={zoom.title}/></div>
    </Modal>}
  </section>
}

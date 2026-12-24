import React from 'react'
import { Mol } from '../../components/WorkbenchUi'

export default function FragmentSplitPreview({ splitPreview }) {
  return <section className="fragment-split-preview" aria-label="子 R 位拆分预览">
    <div className="split-preview-head">
      <strong>拆分匹配结果</strong>
      <span role="status">已匹配同组 {splitPreview.matched_count} / {splitPreview.total_site_fragments} 种 {splitPreview.site_label || `R${splitPreview.site}`} 片段（覆盖 {splitPreview.matched_molecule_count} 个分子）
        {splitPreview.unmatched_count>0?`，其余 ${splitPreview.unmatched_count} 种保留为具体基团`:''}。</span>
    </div>
    {!!splitPreview.limited_fragments?.length&&<details>
      <summary>搜索达到上限，已保留 {splitPreview.limited_fragments.length} 种原片段</summary>
      {splitPreview.limited_fragments.map(item=><p key={item.smiles}>
        {item.input_ids.join('、')}　<code>{item.smiles}</code>　{item.reason}
      </p>)}
    </details>}
    <div className="split-preview-grid">
      <div className="split-preview-card">
        <strong>{splitPreview.site_label || `R${splitPreview.site}`} 骨架（含 {splitPreview.variables.join('、')}）</strong>
        <Mol smiles={splitPreview.figure} compact monochrome substituent alt="拆分后的子位点骨架"/>
      </div>
      {splitPreview.per_variable_values.map(entry=><div className="split-preview-card" key={entry.name}>
        <strong>{entry.name} 取值（{entry.values.length} 种）</strong>
        <div className="split-value-thumbs">
          {entry.values.map((val, idx)=>val
            ? <Mol key={val} smiles={val} compact monochrome substituent alt={`${entry.name} 取值 ${idx+1}`}/>
            : <span key="H" className="chip">氢 (H)</span>)}
        </div>
      </div>)}
    </div>
  </section>
}

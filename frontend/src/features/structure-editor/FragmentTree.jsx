import React from 'react'
import { Mol } from '../../components/WorkbenchUi'
import { DecisionDialog, SaveImpact } from '../revisions/RevisionSave'
import './FragmentTree.css'

export default function FragmentTree({plan,busy,onBack,onSave}) {
  const depth=Math.max(...plan.layers.map(item=>item.level))
  return <DecisionDialog title="分层拆分预览" busy={busy} onBack={onBack} className="fragment-tree">
    <p>按当前稿的原片段拆出 {depth} 层，保留实际配对。画布上未保存的修改不会写入这份新稿。</p>
    {plan.layers.map(layer=><section key={layer.variables.join('/')} aria-label={layer.site_label+' 分层'}>
      <div className="tree-heading">
        <strong>第 {layer.level} 层　{layer.site_label} → {layer.variables.join('、')}</strong>
        <span>归纳 {layer.matched_count} / {layer.total_site_fragments} 种片段 · 涉及 {layer.matched_molecule_count} 条</span>
      </div>
      <div className="tree-structure">
        <Mol smiles={layer.figure} compact monochrome substituent alt={layer.site_label+' 保留骨架'}/>
        {layer.variables.length>1 ? <div className="tree-pairs" aria-label="原分子取值配对">
          {layer.pairings.map((pair,index)=><div key={index}>
            <span>{pair.ids.join('、')}</span>
            {pair.values.map((value,i)=><div key={layer.variables[i]}>
              <b>{layer.variables[i]}</b>
              {value ? <Mol smiles={value} compact monochrome substituent alt={layer.variables[i]+' 取值'}/> : 'H'}
            </div>)}
          </div>)}
        </div> : <div>{layer.per_variable_values.map(row=><div className="tree-values" key={row.name}>
          <b>{row.name}</b>
          <div>{row.values.map(value=>value
            ? <Mol key={value} smiles={value} compact monochrome substituent alt={row.name+' 取值'}/>
            : <span key="H">H</span>)}</div>
        </div>)}</div>}
      </div>
      {layer.retained_ids.length>0&&<details>
        <summary>保留原有取值或拆分 · {layer.retained_ids.length} 条</summary>
        <div>{layer.retained_ids.join('、')}</div>
      </details>}
    </section>)}
    {plan.rejected>0&&<p>更深的子变量在原分子上有多种位置，仅展示已通过核验的层级。</p>}
    {plan.limited&&<p>已达到本次搜索上限，其余原片段保留，可在保存后继续手动拆分。</p>}
    <div className="tree-impact"><SaveImpact item={plan.strict}/></div>
    {plan.blocked&&<p className="alert warn" role="alert">{plan.blocked}</p>}
    <div className="modal-footer">
      <button type="button" className="button secondary" data-initial-focus disabled={busy} onClick={onBack}>返回画布</button>
      <button type="button" className="button primary" disabled={busy||!plan.preview_id} onClick={onSave}>另存分层拆分结果</button>
    </div>
  </DecisionDialog>
}

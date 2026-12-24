import React from 'react'
import { Mol } from '../../../components/WorkbenchUi'
import { isHydrogenSmiles, directBondLabel } from './LinkedRSites'

export function ChainClassPreview({item, labels, action, skipped=false}) {
  return <details className={'chain-class-preview'+(skipped?' chain-class-skipped':'')}>
    <summary><span>{item.label}</span><small>{item.ids.length} 条{skipped?' · 暂不采用':''}</small></summary>
    <div className="chain-class-content">
      <p>{item.reason}</p>
      {item.examples.map(example=><div className="chain-class-figures" key={example.ids[0]}>
        <figure>
          <figcaption>原片段</figcaption>
          <Mol smiles={example.original} compact monochrome substituent alt="本类原片段示例"/>
        </figure>
        {example.cut.map((smiles,index)=><figure key={example.sites[index]}>
          <figcaption>{labels[example.sites[index]]||example.sites[index]}</figcaption>
          {isHydrogenSmiles(smiles) ? <div className="chain-hydrogen">氢（H）</div>
            : directBondLabel(smiles) ? <div className="chain-hydrogen">{directBondLabel(smiles)}</div>
            : <Mol smiles={smiles} compact monochrome substituent/>}
        </figure>)}
      </div>)}
      <details className="chain-class-inputs">
        <summary>查看本类编号</summary>
        <p>{item.ids.join('、')}</p>
      </details>
      {action}
    </div>
  </details>
}

export function LinkedRReusePreview({result, labels, disabled, onApply}) {
  return <div className="linked-r-original-box linked-r-reuse-preview" role="region" aria-label="同类分子复用预览">
    <p>{result.similar_ids.length
      ? `本组外另有 ${result.similar_ids.length} 条符合相同切口条件并通过还原。编号 ${result.similar_ids.join('、')}`
      : '其余待确认分子暂无可唯一对齐的同类拆分方式。'}</p>
    {result.pending_count>0&&<small className="muted">本次预览仍有 {result.pending_count} 条待确认。</small>}
    {result.examples.length>0&&<ChainClassPreview item={{
      label:'核对同类分子的拆分方式',
      reason:result.kind?'连接端点唯一对齐，且每条都能拼回原分子。':'切口环境和保留的近端片段一致。',
      ids:result.similar_ids,examples:result.examples,
    }} labels={labels}/>}
    {result.similar_ids.length>0&&<button type="button" className="button primary small" disabled={disabled} onClick={onApply}>
      对本组及同类应用
    </button>}
  </div>
}

export function LinkedRepairPreview({preview}) {
  if (!preview) return null
  return <div className="linked-r-original-box" role="region" aria-label="建议整批保存前检查">
    <strong>整批保存前检查</strong>
    {preview.status&&<p>整批状态为{{needs_correction:'需要修正',partial:'核算未完成',expanded:'范围有额外结构',verified:'已通过核对'}[preview.status]||'待核对'}</p>}
    <p>还原成功数：{preview.before} → {preview.after} / {preview.total}</p>
    <p>待处理 {preview.remaining} · 受保护 {preview.protected} · 已选 {preview.selected}</p>
    {preview.extra_count>0&&<p className="muted">已发现{!preview.scope_complete&&'至少'} {preview.extra_count} 个额外结构。</p>}
    {preview.scope_complete===false&&<p className="muted">范围尚未算完，结果可能不完整。</p>}
    {preview.withheld_ids?.length>0&&<p>需人工核对的编号为 {preview.withheld_ids.slice(0,10).join('、')}{preview.withheld_ids.length>10?' 等':''}</p>}
    {preview.reason&&<p className={preview.can_apply===false?'field-error':'muted'} role={preview.can_apply===false?'alert':'status'}>{preview.reason}</p>}
    {preview.can_apply===false&&!preview.reason&&<p className="field-error" role="alert">整批保存前检查未通过，不能采用或复用此建议。可手工处理。</p>}
  </div>
}

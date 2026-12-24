import React, { useState } from 'react'
import { Mol } from '../../components/WorkbenchUi'
import { DecisionDialog, planBlocked, SaveImpact } from '../revisions/RevisionSave'

function UnassignedScan({ scan, inclusion, canChoose, include, onInclude, busy }) {
  if (!scan && !inclusion) return null
  const ids = inclusion?.include_ids || scan.eligible_ids
  const reasons = new Map()
  for (const {id,reason} of scan?.pending || []) {
    if (!reasons.has(reason)) reasons.set(reason, [])
    reasons.get(reason).push(id)
  }
  return <>
    {scan?.total>0 && <span>本批有 {scan.total} 条未归组，其他组的分子不会移入本组。</span>}
    {ids.length>0 && <details>
      <summary>可补入的编号（{ids.length}）</summary>
      {ids.join('、')}
    </details>}
    {reasons.size>0 && <details>
      <summary>暂不补入的编号及原因（{scan.pending.length}）</summary>
      {[...reasons].map(([reason,items])=><div key={reason}>{items.join('、')} · {reason}</div>)}
    </details>}
    {scan?.note && <span className="core-loss">{scan.note}</span>}
    {inclusion && canChoose && <label className="check-inline">
      <input type="checkbox" disabled={busy} checked={include} onChange={event=>onInclude(event.target.checked)}/>
      同时补入 {ids.length} 条未归组分子
    </label>}
  </>
}

function CutPositions({options, selected, busy, onChoose}) {
  return <div role="group" aria-label="预览不同拆分位置">
    <p>选择切分位置后会重新检查全部分子影响。暂不选择时，多种拆分方式都能还原的分子留待核对。</p>
    <div className="core-options">
      {options.map(option=>{
        const active = option.id===selected
        return <button type="button" key={option.id} className={'position-strategy-card'+(active?' selected':'')}
          aria-label={option.title} aria-pressed={active} disabled={busy} onClick={()=>{if (!active) onChoose(option.id)}}>
          <div className="position-strategy-head">
            <strong>{option.title}</strong>
            <span className="chip">{active?'已选择':'可预览'} · 匹配 {option.matching} 条</span>
          </div>
          <small className="muted">{option.description}</small>
          <div className="linked-r-split-preview position-multi-preview">
            {[['靠近骨架',option.sample_near],['外侧基团',option.sample_far]].map(([label,samples])=>
              <div key={label}>
                <small>{label}示例</small>
                <Mol smiles={samples[0]} compact monochrome substituent alt={label+'示例'}/>
              </div>)}
          </div>
        </button>
      })}
    </div>
    {selected&&<button type="button" className="text-button" disabled={busy} onClick={()=>onChoose(null)}>取消选择，暂不切分</button>}
  </div>
}

export function CoreDecision({ plan, busy, error, onBack, onApply, onPosition }) {
  const [includePreview, setIncludePreview] = useState(null)
  const [authorized,setAuthorized]=useState(null)
  const include = includePreview===plan.preview_id
  const inclusion = plan.include_unassigned
  const current = inclusion && (include || plan.strict.unchanged) ? 'include_unassigned' : 'strict'
  return <DecisionDialog title="核对母核变化" busy={busy} pending="正在处理母核改动…" onBack={onBack}>
    <p>{plan.strict.retry ? '重算的是已保存的通式，未使用画布上未保存的修改。' : '当前版本尚未修改。'}
      保存后会同步更新通式和权利要求草稿。</p>
    {!!plan.strict.position_choices?.length && plan.replacement &&
      <CutPositions options={plan.strict.position_choices} selected={plan.strict.selected_position} busy={busy} onChoose={onPosition}/>}
    <div className="core-options">
      {[current,'alternative'].map(choice => {
        const item = plan[choice]
        if (!item) return null
        const alt = choice === 'alternative'
        const label = alt ? '备选 · 补回连接位 R'+item.port : item.retry ? '沿用已保存的图' : '按当前画法'
        const action = choice === 'include_unassigned' ? `确认补入 ${item.include_ids.length} 条并保存`
          : alt ? '确认改图并保存备选' : item.retry ? '保存重算结果'
          : plan.strict.selected_position ? '按此拆分方式保存' : '按画布保存待核对稿'
        return <section key={alt?'alternative':'strict'}>
          <strong>{label}</strong>
          <Mol smiles={item.core} xSites={item.x_sites} monochrome alt={label}/>
          {!alt && <UnassignedScan scan={plan.strict.unassigned_scan} inclusion={inclusion}
            canChoose={!plan.strict.unchanged} include={include} busy={busy}
            onInclude={checked=>setIncludePreview(checked?plan.preview_id:null)}/>}
          <SaveImpact item={item}/>
          {alt && <span>将原来连接 {item.removed.map(n=>'R'+n).join('、')} 的部分移入取代基。请确认新增位置。</span>}
          {item.can_request_chain&&<label><input type="checkbox" checked={authorized===plan.preview_id+choice}
            onChange={e=>setAuthorized(e.target.checked?plan.preview_id+choice:null)}/> 我已获授权，同意本次保存后将原分子和切分示例发给外部 WorkBuddy 辅助归属。</label>}
          {!item.unchanged&&<button type="button" className="button secondary" disabled={busy || planBlocked(item)} onClick={()=>onApply(choice,item.can_request_chain&&authorized===plan.preview_id+choice)}>
            {action}</button>}
        </section>
      })}
    </div>
    {error && <p role="alert" className="field-error">{error}</p>}
    <button type="button" className="button primary" autoFocus disabled={busy} onClick={onBack}>返回画布</button>
  </DecisionDialog>
}

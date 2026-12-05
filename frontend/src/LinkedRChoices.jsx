import React, { useEffect, useId, useState } from 'react'
import { Pencil } from 'lucide-react'
import { api } from './api'
import { Busy, Field, Modal, Mol } from './common'

export const linkedRValue = /^(R[1-9][0-9]*)=(.+)$/
const portPattern = /\[(?:\d+)?\*:(\d+)\]/g
const hydrogenPattern = /^(?:\[H\]\[\*:\d+\]|\[\*:\d+\]\[H\])$/
const bondNames = {SINGLE:'单键', DOUBLE:'双键', TRIPLE:'三键', AROMATIC:'芳香键'}

function isHydrogenSmiles(value) {
  return Boolean(value && hydrogenPattern.test(value.trim()))
}

export function useLinkedRSites(core) {
  const [response, setResponse] = useState(null)
  useEffect(()=>{
    if (!core || !/\[(?:\d+)?\*:\d+\]/.test(core)) return
    let active = true
    const timer = setTimeout(()=>{
      api('/structure/linked-r?'+new URLSearchParams({smiles:core}))
        .then(({sites, site_labels, chain})=>{if (active) setResponse({core,sites,siteLabels:site_labels||{},chain:chain||[]})})
        .catch(error=>{if (active) setResponse({core,error:error.message})})
    },170)
    return ()=>{active=false;clearTimeout(timer)}
  },[core])
  return response?.core === core ? response : null
}

export function LinkedRGuide({sites, options, listId, onHighlight, compact=false, siteLabels={}}) {
  return <section className="linked-r-guide" aria-label="相连 R 位的连接端点">
    <strong>相连 R 位的连接端点</strong>
    {!compact&&<p className="muted">每个相连位点都有明确的接回方向。点选蓝色端点可在上方通式高亮对应骨架原子。</p>}
    <dl>{Object.entries(sites).map(([site,ports])=><React.Fragment key={site}>
      <dt>{siteLabels[site]||site}</dt>
      <dd>{ports.map(({port, target, bond_type, atom_index})=>{
        const text = `[*:${port}] 接${siteLabels[target]||target}${atom_index==null?'':`原子 ${atom_index+1}`}（${bondNames[bond_type] || bond_type}）`
        return atom_index==null ? <span key={port}>{text}</span> :
          <button key={port} type="button" className="text-button" onClick={()=>onHighlight(atom_index)}>{text}</button>
      })}</dd>
    </React.Fragment>)}</dl>
    {Object.entries(options).map(([site,values])=><datalist key={site} id={listId+site}>
      {values.map(value=><option key={value} value={value}/>)}
    </datalist>)}
  </section>
}

function splitCombo(combo) {
  const values = {}
  const ordinary = []
  for (const part of combo) {
    const match = part.match(linkedRValue)
    if (match) values[match[1]]=match[2]
    else ordinary.push(part)
  }
  return {values,ordinary}
}

function fragmentOwners(part) {
  return [...part.matchAll(portPattern)].map(match=>'R'+match[1])
}

function belongsToLinkedSites(part,sites) {
  const owners=fragmentOwners(part)
  return owners.length>0&&owners.every(owner=>Object.hasOwn(sites,owner))
}

function LinkedSitePreview({value, site}) {
  if (!value?.trim()) return <div className="linked-site-preview empty">尚未填写</div>
  if (isHydrogenSmiles(value)) return <div className="linked-site-preview"><span className="chip">氢 (H)</span></div>
  return <div className="linked-site-preview"><Mol smiles={value} compact monochrome substituent alt={`${site} 片段预览`}/></div>
}

export function LinkedRCombo({combo, sites, label, listId, onChange, compact=false, options={}, openEditor=null, siteLabels={}}) {
  const {values, ordinary}=splitCombo(combo)
  const [ordinaryText,setOrdinaryText]=useState(null)
  const siteNames=Object.keys(sites)

  function changeValue(site, value) {
    const updated={...values,[site]:value}
    const complete=siteNames.every(name=>updated[name]?.trim())
    const remaining=complete ? ordinary.filter(part=>!belongsToLinkedSites(part,sites)) : ordinary
    onChange([...remaining,...Object.entries(updated).filter(([,text])=>text.trim()).map(([name,text])=>name+'='+text)])
  }

  function drawSite(site, ports) {
    if (!openEditor) return
    const currentValue = values[site] || ''
    const portDesc = ports.map(({port, target, bond_type}) =>
      `R${port}（接${siteLabels[target]||target}，${bondNames[bond_type] || bond_type}）`).join('、')
    openEditor(currentValue, async molfile => {
      const {smiles} = await api('/structure/molfile-to-smiles', {method:'POST', body:{molfile}})
      changeValue(site, smiles)
    }, {
      title: `绘制 ${siteLabels[site]||site} 片段`,
      hint: `请用左侧「R-Group」工具标出该片段的连接端点：${portDesc}。保存后会自动填入。`,
      submitLabel: '使用此片段',
      direct: true,
      outputMolfile: true,
    })
  }

  return <div className="linked-r-combo" aria-label={label}>
    {Object.entries(sites).map(([site,ports])=>{
      const display=siteLabels[site]||site
      const currentValue = values[site] || ''
      const singleBondPort = ports.length === 1 && ports[0].bond_type === 'SINGLE' ? ports[0].port : null
      const reusable = (options[site] || []).filter(item => item !== currentValue).slice(0, 6)
      return <div className="linked-r-site-card" key={site}>
        {compact&&<div className="linked-r-site-head">
          <strong>{display}</strong>
          <div className="linked-r-site-actions">
            {singleBondPort!=null&&<button type="button" className="text-button"
              onClick={()=>changeValue(site, `[H][*:${singleBondPort}]`)}>设为氢 (H)</button>}
            {openEditor&&<button type="button" className="button secondary small"
              onClick={()=>drawSite(site, ports)}><Pencil size={13}/>画布绘制</button>}
          </div>
        </div>}
        {compact&&<LinkedSitePreview value={currentValue} site={display}/>}
        {compact&&reusable.length>0&&<div className="linked-reuse-row">
          <small className="muted">复用已填片段：</small>
          <div className="linked-reuse-thumbs">
            {reusable.map((item, idx)=><button type="button" key={item} className="linked-reuse-btn"
              title="点击直接复用此片段" onClick={()=>changeValue(site, item)}>
              {isHydrogenSmiles(item) ? <span>氢 (H)</span> : <Mol smiles={item} compact monochrome substituent alt={`${display} 已有片段 ${idx+1}`}/>}
            </button>)}
          </div>
        </div>}
        <Field label={compact?`${display} 取值`:`${label} · ${display} 取值`}>
          <input className="mono" value={currentValue} maxLength={3980} list={listId+site}
            placeholder={ports.map(({port})=>`[*:${port}]`).join('、')}
            onChange={event=>changeValue(site,event.target.value)}/>
        </Field>
      </div>
    })}
    {!compact&&<Field label={`${label} · 其余取代基与 X 位`}>
      <input className="mono" value={ordinaryText ?? ordinary.join(' | ')} placeholder="多个片段用 | 分隔"
        onChange={event=>{
          const text=event.target.value
          setOrdinaryText(text)
          onChange([...Object.entries(values).map(([site,value])=>site+'='+value),
            ...text.split('|').map(part=>part.trim()).filter(Boolean)])
        }} onBlur={()=>setOrdinaryText(null)}/>
    </Field>}
  </div>
}

export function linkedROptions(group) {
  const choices={}
  for (const combo of [...Object.values(group.assignments),...(group.combinations||[])]) {
    for (const [site,value] of Object.entries(splitCombo(combo).values)) {
      const options=choices[site] ||= new Set()
      if (value.trim()) options.add(value.trim())
    }
  }
  return Object.fromEntries(Object.entries(choices).map(([site,values])=>[site,[...values]]))
}

function LinkedRBatch({path, name, assignments, canReset, saving, mode, onApply, onReplaceAll, onReset, onBusy}) {
  const [catalog,setCatalog]=useState(null)
  const [selectedStrategy,setSelectedStrategy]=useState('')
  const [selected,setSelected]=useState('')
  const [instruction,setInstruction]=useState('')
  const [report,setReport]=useState(null)
  const [reviewOpen,setReviewOpen]=useState(false)
  const [reviewMessage,setReviewMessage]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const assignmentsKey=JSON.stringify(assignments)

  useEffect(()=>{
    let active=true
    api(path,{method:'POST',body:{group:name,assignments}})
      .then(result=>{
        if (!active) return
        setCatalog(result)
        setSelectedStrategy(prev=>result.position_strategies?.some(s=>s.id===prev) ? prev : (result.position_strategies?.[0]?.id || ''))
        setSelected(prev=>result.options.some(opt=>opt.retained_fragment===prev) ? prev : '')
      })
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,name,assignmentsKey])

  const strategies=catalog?.position_strategies || []
  const activeStrategy=strategies.find(s=>s.id===selectedStrategy) || strategies[0]
  const choice=catalog?.options.find(option=>option.retained_fragment===selected) || catalog?.options[0]

  async function applyPosition() {
    if (!activeStrategy) return
    setBusy(true);onBusy(true);setError('');setReviewMessage('')
    try {
      const needRemerge=(catalog?.remaining ?? 0)===0
      const result=await api(path,{method:'POST',body:{
        group:name, strategy:activeStrategy.id, assignments, remerge:needRemerge,
      }})
      onApply(result.assignments)
      const appliedCount=Object.keys(result.assignments || {}).length
      setReport({
        kind:'position',
        applied:appliedCount,
        pendingGroups:result.pending_groups,
        stats:result.stats,
        title:activeStrategy.title,
      })
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  async function applyReviewCut(reviewGroup, cut) {
    setBusy(true);onBusy(true);setError('');setReviewMessage('')
    try {
      const selectedAssignments=Object.fromEntries(reviewGroup.ids.map(id=>[id, assignments[id]]))
      const result=await api(path,{method:'POST',body:{
        group:name, assignments:selectedAssignments, remerge:true, review_cut:[cut.near, cut.far],
      }})
      const count=Object.keys(result.assignments).length
      onApply(result.assignments)
      setReport(current=>({...current, pendingGroups:[
        ...(current?.pendingGroups ?? catalog.pending_groups ?? []).filter(item=>item!==reviewGroup),
        ...result.pending_groups,
      ]}))
      setReviewMessage(`本组 ${count} / ${reviewGroup.ids.length} 条通过回拼校验。`)
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  async function applyAi() {
    setBusy(true);onBusy(true);setError('');setReviewMessage('')
    try {
      const needRemerge=(catalog?.remaining ?? 0)===0
      const result=await api(path,{method:'POST',body:{
        group:name, ai_assign:true, instruction:instruction.trim(), assignments, remerge:needRemerge,
      }})
      onApply(result.assignments)
      const appliedCount=Object.keys(result.assignments || {}).length
      setReport({
        kind:'ai',
        applied:appliedCount,
        pending:result.pending || [],
        stats:result.stats,
        summary:result.summary,
        aiSource:result.ai_source,
      })
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  async function applyExact() {
    if (!choice) return
    setBusy(true);onBusy(true);setError('')
    try {
      const result=await api(path,{method:'POST',body:{group:name,retained_fragment:choice.retained_fragment,assignments}})
      const applied=onApply(result.assignments)
      setReport({kind:'exact', applied, pending:result.pending, preserved:result.preserved+Object.keys(result.assignments).length-applied})
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  async function rechoose() {
    setBusy(true);onBusy(true);setError('');setReport(null);setReviewMessage('')
    try {
      const result=await api(path,{method:'POST',body:{group:name,assignments,remerge:true}})
      if (result.merged_assignments) onReplaceAll(result.merged_assignments)
      setCatalog(result)
      setSelected('')
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  function reset() {
    setReport(null);setReviewMessage('');onReset()
  }

  if (!catalog) return error?<p className="field-error" role="alert">{error}</p>:<Busy>正在按化学键分析各分子基团分段…</Busy>
  const total=catalog.total ?? (catalog.preserved + (choice?.matching || 0))
  const remaining=catalog.remaining ?? Math.max(0, total - catalog.preserved)
  const nearDisplay=catalog.near_label || catalog.near_site
  const farDisplay=catalog.far_label || catalog.far_site
  const unitStats=catalog.unit_stats || {two_unit:0, multi_unit:0, single_unit:0}
  const reviewGroups=report?.pendingGroups ?? catalog.pending_groups ?? []
  const reviewCount=reviewGroups.reduce((count, item)=>count+item.ids.length, 0)

  if (mode === 'position') {
    return <section className="linked-r-batch" aria-label="按位置拆分">
      <div className="linked-r-progress-bar">
        <span>
          已拆完 <strong>{catalog.preserved} / {total}</strong> 条
          {(unitStats.two_unit>0 || unitStats.multi_unit>0) &&
            <small className="muted">（含 {unitStats.two_unit} 条 2 段片段、{unitStats.multi_unit} 条 3+ 段片段）</small>}
        </span>
        <div className="linked-r-site-actions">
          {canReset&&<button type="button" className="text-button" disabled={saving||busy} onClick={reset}>恢复打开前状态</button>}
        </div>
      </div>

      {strategies.length === 0 ? <p className="muted">当前原片段无法按化学键位置自动分段，可切到「按相同片段拆分」或「单条微调」。</p> : <>
        <p className="muted">
          按分子结构位置切分，<strong>同一位置允许不同环系或不同连接基</strong>，系统会自动汇总该位置的全部取值范围（无需逐条画图）。
        </p>
        <div className="position-strategy-list" role="radiogroup" aria-label="按位置切分方案">
          {strategies.map(strat=>{
            const active = strat.id === activeStrategy?.id
            return <button type="button" key={strat.id} role="radio" aria-checked={active}
              className={'position-strategy-card'+(active?' selected':'')} disabled={saving||busy}
              onClick={()=>setSelectedStrategy(strat.id)}>
              <div className="position-strategy-head">
                <strong>{strat.title}</strong>
                <span className="chip">覆盖 {strat.matching} / {total} 条</span>
              </div>
              <small className="muted">{strat.description}</small>
              <div className="position-strategy-counts">
                <span>{nearDisplay} 汇总 <strong>{strat.unique_near_count}</strong> 种不同基团</span>
                <span>{farDisplay} 汇总 <strong>{strat.unique_far_count}</strong> 种不同基团</span>
              </div>
            </button>
          })}
        </div>

        <div className="position-apply-row">
          <button type="button" className="button primary small" disabled={saving||busy||!activeStrategy} onClick={applyPosition}>
            {busy?'正在按位置逐条回拼校验…':`按此位置一键拆分 ${activeStrategy?.matching || 0} 条`}
          </button>
          {remaining===0&&!canReset&&<small className="muted">当前已按默认位置拆完；点此可直接一键切换成所选位置。</small>}
        </div>

        {activeStrategy && <div className="linked-r-split-preview position-multi-preview">
          <div>
            <strong>靠近骨架 · {nearDisplay} 位置汇总（共 {activeStrategy.unique_near_count} 种）</strong>
            <div className="position-sample-thumbs">
              {activeStrategy.sample_near.map((smi, idx)=><div className="position-sample-thumb" key={smi}>
                <Mol smiles={smi} compact monochrome substituent alt={`${nearDisplay} 示例 ${idx+1}`}/>
              </div>)}
            </div>
            <small className="muted">以上不同基团均会归入 {nearDisplay} 的取值范围（一端接骨架，另一端接 {farDisplay}）</small>
          </div>
          <div>
            <strong>外侧位置 · {farDisplay} 位置汇总（共 {activeStrategy.unique_far_count} 种）</strong>
            <div className="position-sample-thumbs">
              {activeStrategy.sample_far.map((smi, idx)=><div className="position-sample-thumb" key={smi}>
                {isHydrogenSmiles(smi)
                  ? <span className="chip">氢 (H)</span>
                  : <Mol smiles={smi} compact monochrome substituent alt={`${farDisplay} 示例 ${idx+1}`}/>}
              </div>)}
            </div>
            <small className="muted">以上外侧基团均会归入 {farDisplay} 的取值范围</small>
          </div>
        </div>}

      </>}

      {unitStats.multi_unit > 0 && <div className="ai-linked-split-box" role="region" aria-label="多段片段智能归属">
        <div className="ai-linked-split-head">
          <strong>2 段自动对应 + 3+ 段智能归属</strong>
          <small className="muted">
            {catalog.ai_available ? '已连接 AI 模型，结合化学回拼校验' : '本地结构一致性算法 + 逐条 RDKit 回拼校验'}
          </small>
        </div>
        <p className="muted">
          2 段片段（{unitStats.two_unit} 条）直接第 1 段归 {nearDisplay}、第 2 段归 {farDisplay}；3 段及以上片段（{unitStats.multi_unit} 条）可输入偏好说明，自动统一归属。
        </p>
        <div className="ai-linked-split-controls">
          <input aria-label="多段归属偏好" maxLength={200} value={instruction} disabled={saving||busy}
            placeholder={`可选：如「连接基和第一个环归 ${nearDisplay}，外侧基团归 ${farDisplay}」`}
            onChange={event=>setInstruction(event.target.value)}/>
          <button type="button" className="button secondary small" disabled={saving||busy} onClick={applyAi}>
            {busy?'正在智能归属…':'一键智能归属'}
          </button>
        </div>
      </div>}

      {error&&<p className="field-error" role="alert">{error}</p>}
      {(report?.kind==='position'||report?.kind==='ai')&&<div className="linked-r-batch-report" role="status">
        {report.summary ? `${report.summary} ` : ''}
        已通过 RDKit 逐条回拼校验并拆分 <strong>{report.applied}</strong> 条
        {report.stats ? `（2 段直接对应 ${report.stats.two_unit} 条，3+ 段归属 ${report.stats.multi_unit} 条；汇总 ${report.stats.unique_near} 种 ${nearDisplay} 和 ${report.stats.unique_far} 种 ${farDisplay}）` : ''}。
        点击下方「保存并重新核算」即可按位点重写整份权利要求草稿。
        {report.pending?.length>0&&<details className="inline-details"><summary>未匹配 {report.pending.length} 条</summary>
          <ul>{report.pending.map(row=><li key={row.id}>{row.id} · {row.reason}</li>)}</ul>
        </details>}
      </div>}
      {reviewCount>0&&<details className="inline-details" onToggle={event=>setReviewOpen(event.currentTarget.open)}>
        <summary>待确认 {reviewCount} 条（{reviewGroups.length} 组）</summary>
        <p className="muted">同组只需选择一次。未匹配或未通过回拼的分子保留原有取值。</p>
        {reviewOpen&&reviewGroups.map(item=><section key={item.ids[0]} className="linked-r-original-box">
          <strong>{item.ids.length} 条 · {item.reason}</strong>
          <p className="muted">{item.ids.join('、')}</p>
          {item.original&&<Mol smiles={item.original} compact monochrome substituent alt="本组原片段"/>}
          {item.cuts.map(cut=><div className="linked-r-split-preview" key={JSON.stringify([cut.near,cut.far])}>
            <div><strong>{nearDisplay}</strong><Mol smiles={cut.near} compact monochrome substituent alt={`${nearDisplay} 候选片段`}/></div>
            <div><strong>{farDisplay}</strong>{isHydrogenSmiles(cut.far)?<span className="chip">氢 (H)</span>:
              <Mol smiles={cut.far} compact monochrome substituent alt={`${farDisplay} 候选片段`}/>}</div>
            <button type="button" className="button secondary small linked-r-review-action" disabled={saving||busy}
              onClick={()=>applyReviewCut(item,cut)}>对此组采用该切法</button>
          </div>)}
        </section>)}
      </details>}
      {reviewMessage&&<p role="status">{reviewMessage}</p>}
    </section>
  }

  return <section className="linked-r-batch" aria-label="按相同片段拆分">
    <div className="linked-r-progress-bar">
      <span>已拆完 <strong>{catalog.preserved} / {total}</strong> 条{remaining>0?`（还剩 ${remaining} 条待拆分，可连续叠加多种拆法）`:''}</span>
      <div className="linked-r-site-actions">
        {catalog.preserved>0&&<button type="button" className="text-button" disabled={saving||busy} onClick={rechoose}>重新选择切分位置</button>}
        {canReset&&<button type="button" className="text-button" disabled={saving||busy} onClick={reset}>恢复打开前状态</button>}
      </div>
    </div>
    {remaining===0 ? <div className="linked-r-batch-report" role="status">
      {report?.kind==='exact' ? `已回拼通过并填入 ${report.applied} 条，` : ''}全部 {total} 条分子已完成拆分！{canReset ? `点击下方「保存并重新核算」即可按位点重写整份权利要求草稿并新增 ${farDisplay} 段落。` : '如需按完全相同的单一保留片段重新拆分，可点击上方「重新选择切分位置」。'}
    </div> : !choice ? <p className="muted">
      {catalog.preserved ? `已拆完 ${catalog.preserved} 条，剩余 ${remaining} 条无共用相同片段，建议切回「按位置拆分」。`
        : '当前原片段没有可批量使用的相同片段，建议切回「按位置拆分」。'}
    </p> : <>
      <p className="muted">按完全相同的保留片段切分剩余 {nearDisplay}：左侧留在 {nearDisplay}，右侧自动拆到 {farDisplay}。</p>
      <Field label="选择拆法"><select aria-label="选择拆法" value={choice.retained_fragment} disabled={saving||busy} onChange={event=>{
        setSelected(event.target.value)
      }}>
        {catalog.options.map((option, index)=><option key={option.retained_fragment} value={option.retained_fragment}>
          拆法 {index+1} · 匹配 {option.matching} 条{option.hydrogen>0?`（含 ${option.hydrogen} 条氢）`:''}
        </option>)}
      </select></Field>
      {catalog.options.length>1&&<div className="linked-r-option-cards" role="listbox" aria-label="可选拆法图示">
        {catalog.options.slice(0, 6).map((option, index)=>{
          const active = option.retained_fragment === choice.retained_fragment
          return <button type="button" key={option.retained_fragment} role="option" aria-selected={active}
            className={'linked-r-option-card'+(active?' selected':'')} disabled={saving||busy}
            onClick={()=>{setSelected(option.retained_fragment)}}>
            <div className="linked-r-option-meta"><strong>拆法 {index+1}</strong><small>匹配 {option.matching} 条</small></div>
            <Mol smiles={option.retained_fragment} compact monochrome substituent alt={`拆法 ${index+1} 保留结构`}/>
          </button>
        })}
      </div>}
      <div className="linked-r-split-preview">
        <div>
          <strong>靠近骨架 · {nearDisplay} 保留</strong>
          <Mol smiles={choice.retained_fragment} compact monochrome substituent/>
          <small className="muted">一端接回母核骨架，另一端接 {farDisplay}</small>
        </div>
        <div>
          <strong>外侧支链 · {farDisplay} 取值示例</strong>
          {isHydrogenSmiles(choice.far_fragment)
            ? <div className="linked-site-preview"><span className="chip">氢 (H)</span></div>
            : <Mol smiles={choice.far_fragment} compact monochrome substituent/>}
          <small className="muted">其余匹配分子的支链会自动切到 {farDisplay}</small>
        </div>
      </div>
      {choice.hydrogen>0&&<small>{choice.hydrogen} 条短片段以氢作为 {farDisplay} 的取值。</small>}
      {choice.bridged>0&&<small>{choice.bridged} 条保留与 {choice.other_sites.join('、')} 的连接。</small>}
      <button type="button" className="button secondary" disabled={saving||busy} onClick={applyExact}>
        {busy?'正在逐条回拼…':'按这个拆法批量填写'}
      </button>
    </>}
    {error&&<p className="field-error" role="alert">{error}</p>}
    {report?.kind==='exact'&&remaining>0&&<div className="linked-r-batch-report" role="status">
      已回拼通过并填入 {report.applied} 条{report.preserved?`，累计已填 ${report.preserved} 条`:''}。可以继续选择下一种拆法拆分剩余片段，或点击下方「保存并重新核算」。
      {report.pending.length>0&&<details className="inline-details"><summary>本轮未匹配 {report.pending.length} 条</summary>
        <ul>{report.pending.map(row=><li key={row.id}>{row.id} · {row.reason}</li>)}</ul>
      </details>}
    </div>}
  </section>
}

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

function LinkedChainBatch({path, name, assignments, labels, saving, onApply, onBusy, onRetain}) {
  const [catalog,setCatalog]=useState(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [activeGroup,setActiveGroup]=useState(null)
  const [instruction,setInstruction]=useState('')
  const [proposal,setProposal]=useState(null)
  useEffect(()=>{
    let active=true
    setCatalog(null)
    api(path,{method:'POST',body:{group:name,assignments}})
      .then(result=>{if (active) setCatalog(result)})
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,name,assignments])

  async function confirm(group, cut) {
    setBusy(true);onBusy(true);setError('');setMessage('')
    try {
      const selected = Object.fromEntries(group.ids.map(id=>[id,assignments[id]]))
      const result = await api(path,{method:'POST',body:{group:name,assignments:selected,review_cut:cut}})
      onApply(result.assignments)
      setProposal(null)
      setMessage(`本组 ${Object.keys(result.assignments).length} / ${group.ids.length} 条通过回拼校验。`)
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  async function suggest() {
    setBusy(true);onBusy(true);setError('');setMessage('');setProposal(null)
    try {
      const result = await api(path,{method:'POST',body:{group:name,assignments,ai_classify:true,instruction:instruction.trim()}})
      if (result.classes.length) setProposal(result)
      else setMessage('这批片段没有生成可采用的类别。可在下方展开候选切法。')
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  if (!catalog) return error ? <p className="field-error" role="alert">{error}</p> : <Busy>正在检查串联切口…</Busy>
  const choices = catalog.pending_groups.filter(group=>group.cuts.length)
  const focusedGroup = choices.find(group=>group.ids[0]===activeGroup) || choices[0]
  const manual = catalog.pending_groups.filter(group=>!group.cuts.length)
  const choiceCount = choices.reduce((count,group)=>count+group.ids.length,0)
  const manualCount = manual.reduce((count,group)=>count+group.ids.length,0)
  const retained = catalog.retained_formula
  const retainable = retained ? Object.keys(retained.original.assignments).length : 0
  const available = Object.keys(catalog.assignments).length
  const suggested = new Map((proposal?.recommendations || []).map(group=>[group.ids[0],group.option]))
  const classes = proposal?.classes || []
  const remaining = classes.reduce((count,item)=>count+item.ids.length,0)
  function applyClasses(selected) {
    const proposed = Object.fromEntries(selected.flatMap(item=>item.ids.map(id=>[id,proposal.assignments[id]])))
    const count = onApply(proposed)
    setMessage(`已填写 ${count} 条通过回拼的取值，保存后更新草稿。`)
    setProposal(current=>{
      const left = current.classes.filter(item=>!selected.includes(item))
      return left.length ? {...current, classes:left,
        recommendations:current.recommendations.filter(item=>!Object.hasOwn(proposed,item.ids[0]))} : null
    })
  }
  return <section className="linked-r-batch" aria-label="串联变量按位置拆分">
    <p role="status">已拆完并回拼通过 {catalog.preserved} / {catalog.total} 条。</p>
    {available>0&&<button type="button" className="button secondary small" disabled={busy||saving}
      onClick={()=>onApply(catalog.assignments)}>应用 {available} 条唯一切法</button>}
    {choices.length>0&&<div className="ai-linked-split-box" role="region" aria-label="相似片段归类">
      <strong>{catalog.ai_available?'AI 智能归类':'按共同切口归类'}</strong>
      <small className="muted">{catalog.ai_available
        ? 'WorkBuddy 根据共同切口归类，并从可回拼的候选中选择。'
        : 'WorkBuddy 尚未配置。可先在本机按共同切口分组。'}</small>
      <div className="ai-linked-split-controls">
        {catalog.ai_available&&<input aria-label="串联变量归属要求" value={instruction} maxLength={300} disabled={busy||saving}
          placeholder="可选，如让靠近母核的第一个环留在原变量"
          onChange={event=>{setInstruction(event.target.value);setProposal(null)}}/>}
        <button type="button" className="button secondary small" disabled={busy||saving} onClick={suggest}>
          {busy?'正在归类…':catalog.ai_available?'生成 AI 归类建议':'生成本地归类'}
        </button>
      </div>
      {proposal&&<div className="linked-r-batch-report">
        <p role="status">建议 {remaining} 条，归为 {classes.length} 类。
          另有 {proposal.remaining_groups} 个原片段组待确认。</p>
        <div className="chain-class-list">{classes.map(item=><ChainClassPreview key={item.ids[0]}
          item={item} labels={labels} action={<button type="button" className="button secondary small" disabled={busy||saving}
            onClick={()=>applyClasses([item])}>应用此类 {item.ids.length} 条</button>}/>)}</div>
        <button type="button" className="button primary small" disabled={busy||saving}
          onClick={()=>applyClasses(classes)}>应用全部 {classes.length} 类</button>
      </div>}
    </div>}
    {choiceCount>0&&<details className="inline-details">
      <summary>待确认 {choiceCount} 条（{choices.length} 组）</summary>
      <p className="muted">每组选择一次切法。</p>
      {choices.map(group=>{
        const opened = group===focusedGroup
        const recommended = suggested.get(group.ids[0])
        return <section className="linked-r-original-box" key={group.ids[0]}>
          {choices.length===1 ? <p className="muted">{group.ids.join('、')}</p> :
            <button type="button" className="text-button chain-group-toggle" aria-expanded={opened}
              onClick={()=>setActiveGroup(group.ids[0])}>{group.ids.join('、')} · {group.cuts.length} 种切法</button>}
          {recommended&&<small className="muted">归类建议切法 {recommended}</small>}
          {opened&&<>
            {group.original&&<Mol smiles={group.original} compact monochrome substituent alt="本组原片段"/>}
            {group.cuts.map((cut,index)=><div className="linked-r-split-preview" key={JSON.stringify(cut)}>
              {cut.map((smiles,i)=><div key={group.sites[i]}>
                <strong>{labels[group.sites[i]]||group.sites[i]}</strong>
                <Mol smiles={smiles} compact monochrome substituent alt={`${labels[group.sites[i]]||group.sites[i]} 候选片段`}/>
              </div>)}
              <button type="button" className="button secondary small linked-r-review-action" disabled={saving||busy}
                onClick={()=>confirm(group,cut)}>对此组采用切法 {index+1}</button>
            </div>)}
          </>}
        </section>
      })}
    </details>}
    {retained&&<details className="chain-retain-option">
      <summary>{retainable} 条可按原通式整批保留</summary>
      <div className="chain-class-content">
        <p>本组将采用两条通式。{Object.keys(retained.extended.assignments).length} 条使用新通式，
          {retainable} 条沿用增加变量前的通式。两组会一起重新核算。</p>
        <Mol smiles={retained.original.core} xSites={retained.original.x_sites || Number(Boolean(retained.original.x1))}
          compact monochrome alt="用于保留剩余分子的原通式"/>
        <button type="button" className="button primary small" disabled={busy||saving}
          onClick={()=>onRetain(retained)}>采用两条通式并重算</button>
      </div>
    </details>}
    {manualCount>0&&<details className="inline-details">
      <summary>{retained?'查看原通式保留原因':`需核对 ${manualCount} 条（${manual.length} 组）`}</summary>
      <ul>{manual.map(group=><li key={group.ids[0]}>{group.ids.join('、')} · {group.reason}</li>)}</ul>
    </details>}
    {message&&<p role="status">{message}</p>}
    {error&&<p className="field-error" role="alert">{error}</p>}
  </section>
}

export function LinkedRDialog({group, splitPath, hasClaimRestrictions, openEditor=null, onClose, onSave, onFullRules}) {
  const [draft,setDraft]=useState(group)
  const [tab,setTab]=useState(splitPath ? 'position' : 'manual')
  const [batchBusy,setBatchBusy]=useState(false)
  const [allowed,setAllowed]=useState(false)
  const [selected,setSelected]=useState(null)
  const [anchor,setAnchor]=useState(null)
  const [saving,setSaving]=useState(false)
  const [error,setError]=useState('')
  const listId=useId()
  const layout=useLinkedRSites(group.core)
  const sites=layout?.sites
  const siteLabels=layout?.siteLabels || {}
  const siteNames=Object.keys(sites||{})
  const chain=layout?.chain || []
  const batchPath=chain.length ? splitPath : null
  const multiChain=chain.length>2
  const activeTab=batchPath ? tab : 'manual'
  const displayNames=(chain.length ? chain : siteNames).map(s=>siteLabels[s] || s)
  const rows=Object.entries(allowed ? draft.combinations || [] : draft.assignments)
  const currentIndex=Math.max(0,rows.findIndex(([id])=>id===selected))
  const current=rows[currentIndex]
  const initial=current ? (allowed ? group.combinations[currentIndex] : group.assignments[current[0]]) || [] : []
  const previousFragments=splitCombo(initial).ordinary
  const original=previousFragments.filter(part=>belongsToLinkedSites(part,sites||{}))
  const needsFullRules=hasClaimRestrictions||previousFragments.some(part=>{
    const owners=fragmentOwners(part)
    return owners.some(site=>siteNames.includes(site))&&owners.some(site=>!siteNames.includes(site))
  })
  const completed=rows.filter(([,parts])=>{
    const {values}=splitCombo(parts)
    return siteNames.length>0&&siteNames.every(site=>values[site]?.trim())
  }).length
  const rowName=allowed?'允许组合':'分子编号'
  const label=allowed?`第 ${currentIndex+1} 组`:`分子 ${current?.[0]||''}`
  const existingOptions=linkedROptions(draft)

  function applyAssignments(assignments) {
    const accepted=Object.entries(assignments).filter(([id, parts])=>
      JSON.stringify(draft.assignments[id])!==JSON.stringify(parts))
    if (accepted.length) setDraft(old=>({...old,assignments:{...old.assignments,...Object.fromEntries(accepted)}}))
    return accepted.length
  }

  async function save(event) {
    event.preventDefault()
    if (saving||batchBusy||draft===group||!siteNames.length) return
    setSaving(true);setError('')
    try { await onSave(draft) }
    catch (err) { setError(err.message) }
    finally { setSaving(false) }
  }

  async function saveWithOriginal({extended, original}) {
    setSaving(true);setError('')
    try { await onSave(extended, original) }
    catch (err) { setError(err.message) }
    finally { setSaving(false) }
  }

  return <Modal title="设置相连变量拆分" onClose={()=>{if (!saving&&!batchBusy) onClose()}}>
    <form className="dialog-form linked-r-editor" onSubmit={save}>
      {layout?.error ? <p className="field-error" role="alert">{layout.error}</p> : !sites ? <Busy>正在读取连接端点…</Busy> : <>
        <div className="linked-r-overview">
          <Mol smiles={group.core} atoms={anchor==null?null:[anchor]} xSites={group.x_sites??Number(Boolean(group.x1))}
            alt="当前通式" compact monochrome/>
          <p className="linked-r-intro">通式中的相连变量为 <strong>{displayNames.join(chain.length ? '—' : '、')}</strong>。保存取值后会更新草稿。</p>
        </div>
        {activeTab==='manual'&&<LinkedRGuide sites={sites} siteLabels={siteLabels} listId={listId}
          options={existingOptions} onHighlight={setAnchor} compact/>}
        {batchPath&&<>
          <div className="chips" role="tablist" aria-label="相连变量拆分方式">
            <button type="button" role="tab" className={'chip '+(tab==='position'?'selected':'')} aria-selected={tab==='position'}
              disabled={saving||batchBusy} onClick={()=>setTab('position')}>按位置拆分（推荐）</button>
            {!multiChain&&<button type="button" role="tab" className={'chip '+(tab==='exact'?'selected':'')} aria-selected={tab==='exact'}
              disabled={saving||batchBusy} onClick={()=>setTab('exact')}>按相同片段拆分</button>}
            <button type="button" role="tab" className={'chip '+(tab==='manual'?'selected':'')} aria-selected={tab==='manual'}
              disabled={saving||batchBusy} onClick={()=>setTab('manual')}>单条微调</button>
          </div>
          {tab!=='manual'&&(multiChain ? <LinkedChainBatch path={batchPath} name={group.name} assignments={draft.assignments}
            labels={siteLabels} saving={saving} onApply={applyAssignments} onBusy={setBatchBusy} onRetain={saveWithOriginal}/> :
          <LinkedRBatch path={batchPath} name={group.name} assignments={draft.assignments}
            canReset={draft!==group} saving={saving} mode={tab}
            onApply={applyAssignments} onReplaceAll={merged=>setDraft(old=>({...old,assignments:merged}))}
            onReset={()=>setDraft(group)} onBusy={setBatchBusy}/>)}
        </>}
        {activeTab==='manual'&&<>
        {batchPath&&<p className="muted">优先使用「按位置拆分」，个别特殊分子可在这里微调。</p>}
        {Array.isArray(draft.combinations)&&<Field label="填写范围"><select aria-label="填写范围" value={allowed?'allowed':'assigned'} onChange={event=>{
          setAllowed(event.target.value==='allowed');setSelected(null)
        }}><option value="assigned">逐分子取值</option><option value="allowed">自定义允许组合</option></select></Field>}
        {current&&<>
          <div className="linked-r-row-picker">
            <Field label={rowName}><select aria-label={rowName} value={current[0]} onChange={event=>setSelected(event.target.value)}>
              {rows.map(([id],index)=><option key={id} value={id}>{allowed?`第 ${index+1} 组`:id}</option>)}
            </select></Field>
            <small className="muted" role="status">已填写 {completed} / {rows.length}</small>
          </div>
          {original.length>0&&<div className="linked-r-original-box">
            <strong>拆分前的原片段</strong>
            <div className="linked-r-original">{original.map((part,index)=><div key={index}>
              <Mol smiles={part} alt="拆分前的片段" compact monochrome substituent/>
            </div>)}</div>
          </div>}
          <small className="muted">可点「画布绘制」直接画图、点击已有结构复用，或按上方端点编号填写 SMILES。</small>
          <LinkedRCombo key={`${allowed}:${current[0]}`} combo={current[1]} sites={sites} siteLabels={siteLabels} listId={listId} label={label} compact
            options={existingOptions} openEditor={openEditor}
            onChange={value=>setDraft(old=>allowed ? {...old,combinations:old.combinations.map((row,index)=>index===currentIndex?value:row)}
              : {...old,assignments:{...old.assignments,[current[0]]:value}})}/>
          <div className="linked-r-navigation">
            <button type="button" className="text-button" disabled={currentIndex===0} onClick={()=>setSelected(rows[currentIndex-1][0])}>上一条</button>
            <button type="button" className="text-button" disabled={currentIndex===rows.length-1} onClick={()=>setSelected(rows[currentIndex+1][0])}>下一条</button>
          </div>
        </>}
        {!current&&<p className="muted">在完整规则中添加{rowName}后即可填写取值。</p>}
        {(needsFullRules||!current)&&<button type="button" className="text-button" onClick={()=>onFullRules(draft)}>在完整规则中核对其他取代基或条款</button>}
        </>}
      </>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">
        <button type="button" className="button secondary" disabled={saving||batchBusy} onClick={onClose}>取消</button>
        <button className="button primary linked-save-current" disabled={!siteNames.length||draft===group||saving||batchBusy}>{saving?'保存中…':'保存并重新核算'}</button>
      </div>
    </form>
  </Modal>
}

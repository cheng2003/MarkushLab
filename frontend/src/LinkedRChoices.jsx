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
        .then(({sites})=>{if (active) setResponse({core,sites})})
        .catch(error=>{if (active) setResponse({core,error:error.message})})
    },170)
    return ()=>{active=false;clearTimeout(timer)}
  },[core])
  return response?.core === core ? response : null
}

export function LinkedRGuide({sites, options, listId, onHighlight, compact=false}) {
  return <section className="linked-r-guide" aria-label="相连 R 位的连接端点">
    <strong>相连 R 位的连接端点</strong>
    {!compact&&<p className="muted">每个相连位点都有明确的接回方向。点选蓝色端点可在上方通式高亮对应骨架原子。</p>}
    <dl>{Object.entries(sites).map(([site,ports])=><React.Fragment key={site}>
      <dt>{site}</dt>
      <dd>{ports.map(({port, target, bond_type, atom_index})=>{
        const text = `[*:${port}] 接${target}${atom_index==null?'':`原子 ${atom_index+1}`}（${bondNames[bond_type] || bond_type}）`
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

export function LinkedRCombo({combo, sites, label, listId, onChange, compact=false, options={}, openEditor=null}) {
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
      `R${port}（接${target}，${bondNames[bond_type] || bond_type}）`).join('、')
    openEditor(currentValue, async molfile => {
      const {smiles} = await api('/structure/molfile-to-smiles', {method:'POST', body:{molfile}})
      changeValue(site, smiles)
    }, {
      title: `绘制 ${site} 片段`,
      hint: `请用左侧「R-Group」工具标出该片段的连接端点：${portDesc}。保存后会自动填入。`,
      submitLabel: '使用此片段',
      direct: true,
      outputMolfile: true,
    })
  }

  return <div className="linked-r-combo" aria-label={label}>
    {Object.entries(sites).map(([site,ports])=>{
      const currentValue = values[site] || ''
      const singleBondPort = ports.length === 1 && ports[0].bond_type === 'SINGLE' ? ports[0].port : null
      const reusable = (options[site] || []).filter(item => item !== currentValue).slice(0, 6)
      return <div className="linked-r-site-card" key={site}>
        {compact&&<div className="linked-r-site-head">
          <strong>{site}</strong>
          <div className="linked-r-site-actions">
            {singleBondPort!=null&&<button type="button" className="text-button"
              onClick={()=>changeValue(site, `[H][*:${singleBondPort}]`)}>设为氢 (H)</button>}
            {openEditor&&<button type="button" className="button secondary small"
              onClick={()=>drawSite(site, ports)}><Pencil size={13}/>画布绘制</button>}
          </div>
        </div>}
        {compact&&<LinkedSitePreview value={currentValue} site={site}/>}
        {compact&&reusable.length>0&&<div className="linked-reuse-row">
          <small className="muted">复用已填片段：</small>
          <div className="linked-reuse-thumbs">
            {reusable.map((item, idx)=><button type="button" key={item} className="linked-reuse-btn"
              title="点击直接复用此片段" onClick={()=>changeValue(site, item)}>
              {isHydrogenSmiles(item) ? <span>氢 (H)</span> : <Mol smiles={item} compact monochrome substituent alt={`${site} 已有片段 ${idx+1}`}/>}
            </button>)}
          </div>
        </div>}
        <Field label={compact?`${site} 取值`:`${label} · ${site} 取值`}>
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

function LinkedRBatch({path, name, saving, onApply, onBusy}) {
  const [catalog,setCatalog]=useState(null)
  const [selected,setSelected]=useState('')
  const [report,setReport]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

  useEffect(()=>{
    let active=true
    api(path,{method:'POST',body:{group:name}})
      .then(result=>{if (active) setCatalog(result)})
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,name])

  const choice=catalog?.options.find(option=>option.retained_fragment===selected) || catalog?.options[0]
  async function apply() {
    setBusy(true);onBusy(true);setError('');setReport(null)
    try {
      const result=await api(path,{method:'POST',body:{group:name,retained_fragment:choice.retained_fragment}})
      const applied=onApply(result.assignments)
      setReport({applied,pending:result.pending,preserved:result.preserved+Object.keys(result.assignments).length-applied})
    } catch (err) { setError(err.message) }
    finally { setBusy(false);onBusy(false) }
  }

  if (!catalog) return error?<p className="field-error" role="alert">{error}</p>:<Busy>正在查找可以共用的拆法…</Busy>
  if (!choice) return <p className="muted">{catalog.preserved?'已填的取值可在「逐条核对」查看。':'当前原片段没有可批量使用的拆法，请切到「逐条核对」按图示或画布填写。'}</p>
  return <section className="linked-r-batch" aria-label="批量拆分">
    <p className="muted">选择从哪里切开原来的 {catalog.near_site} 片段：左侧留在 {catalog.near_site}，右侧自动拆到 {catalog.far_site}。</p>
    <Field label="选择拆法"><select aria-label="选择拆法" value={choice.retained_fragment} disabled={saving||busy} onChange={event=>{
      setSelected(event.target.value);setReport(null)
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
          onClick={()=>{setSelected(option.retained_fragment);setReport(null)}}>
          <div className="linked-r-option-meta"><strong>拆法 {index+1}</strong><small>匹配 {option.matching} 条</small></div>
          <Mol smiles={option.retained_fragment} compact monochrome substituent alt={`拆法 ${index+1} 保留结构`}/>
        </button>
      })}
    </div>}
    <div className="linked-r-split-preview">
      <div>
        <strong>靠近骨架 · {catalog.near_site} 保留</strong>
        <Mol smiles={choice.retained_fragment} compact monochrome substituent/>
        <small className="muted">一端接回母核骨架，另一端接 {catalog.far_site}</small>
      </div>
      <div>
        <strong>外侧支链 · {catalog.far_site} 取值示例</strong>
        {isHydrogenSmiles(choice.far_fragment)
          ? <div className="linked-site-preview"><span className="chip">氢 (H)</span></div>
          : <Mol smiles={choice.far_fragment} compact monochrome substituent/>}
        <small className="muted">其余匹配分子的支链会自动切到 {catalog.far_site}</small>
      </div>
    </div>
    {choice.hydrogen>0&&<small>{choice.hydrogen} 条短片段以氢作为 {catalog.far_site} 的取值。</small>}
    {choice.bridged>0&&<small>{choice.bridged} 条保留与 {choice.other_sites.join('、')} 的连接。</small>}
    <button type="button" className="button secondary" disabled={saving||busy||Boolean(report)} onClick={apply}>
      {busy?'正在逐条回拼…':'按这个拆法批量填写'}
    </button>
    {error&&<p className="field-error" role="alert">{error}</p>}
    {report&&<div className="linked-r-batch-report" role="status">
      已回拼通过并填入 {report.applied} 条{report.preserved?`，保留已填 ${report.preserved} 条`:''}。点击下方「保存并重新核算」生效。
      {report.pending.length>0&&<details className="inline-details"><summary>待核对 {report.pending.length} 条</summary>
        <ul>{report.pending.map(row=><li key={row.id}>{row.id} · {row.reason}</li>)}</ul>
      </details>}
    </div>}
  </section>
}

export function LinkedRDialog({group, splitPath, hasClaimRestrictions, openEditor=null, onClose, onSave, onFullRules}) {
  const [draft,setDraft]=useState(group)
  const [manual,setManual]=useState(!splitPath)
  const [batchBusy,setBatchBusy]=useState(false)
  const [allowed,setAllowed]=useState(false)
  const [selected,setSelected]=useState(null)
  const [anchor,setAnchor]=useState(null)
  const [saving,setSaving]=useState(false)
  const [error,setError]=useState('')
  const listId=useId()
  const layout=useLinkedRSites(group.core)
  const sites=layout?.sites
  const siteNames=Object.keys(sites||{})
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
    const accepted=Object.entries(assignments).filter(([id])=>
      JSON.stringify(draft.assignments[id])===JSON.stringify(group.assignments[id]))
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

  return <Modal title="设置相连 R 位" onClose={()=>{if (!saving&&!batchBusy) onClose()}}>
    <form className="dialog-form linked-r-editor" onSubmit={save}>
      {layout?.error ? <p className="field-error" role="alert">{layout.error}</p> : !sites ? <Busy>正在读取连接端点…</Busy> : <>
        <p className="linked-r-intro">
          通式中 <strong>{siteNames.join('—')}</strong> 直接相连。这里把原本连在一起的取代基切分成 {siteNames.join(' 和 ')} 两段，保存后系统会逐分子回拼核对。
        </p>
        <div className="linked-r-overview">
          <Mol smiles={group.core} atoms={anchor==null?null:[anchor]} xSites={group.x_sites??Number(Boolean(group.x1))}
            alt="当前通式" compact monochrome/>
          {manual&&<LinkedRGuide sites={sites} listId={listId} options={existingOptions} onHighlight={setAnchor} compact/>}
        </div>
        {splitPath&&<>
          <div className="chips">
            <button type="button" className={'chip '+(!manual?'selected':'')} aria-pressed={!manual}
              disabled={saving||batchBusy} onClick={()=>setManual(false)}>批量拆分</button>
            <button type="button" className={'chip '+(manual?'selected':'')} aria-pressed={manual}
              disabled={saving||batchBusy} onClick={()=>setManual(true)}>逐条核对</button>
          </div>
          <div hidden={manual}><LinkedRBatch path={splitPath} name={group.name} saving={saving}
            onApply={applyAssignments} onBusy={setBatchBusy}/></div>
        </>}
        {manual&&<>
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
          <LinkedRCombo key={`${allowed}:${current[0]}`} combo={current[1]} sites={sites} listId={listId} label={label} compact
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
        <button className="button primary" disabled={!siteNames.length||draft===group||saving||batchBusy}>{saving?'保存中…':'保存并重新核算'}</button>
      </div>
    </form>
  </Modal>
}

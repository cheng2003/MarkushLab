import React, { useEffect, useId, useState } from 'react'
import { api } from './api'
import { Busy, Field, Modal, Mol } from './common'

export const linkedRValue = /^(R[1-9][0-9]*)=(.+)$/
const portPattern = /\[(?:\d+)?\*:(\d+)\]/g
const bondNames = {SINGLE:'单键', DOUBLE:'双键', TRIPLE:'三键', AROMATIC:'芳香键'}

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
    {!compact&&<p className="muted">按下面的编号填写片段 SMILES。逐编号填写整组取值，已填过的片段可以重复选择。</p>}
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

export function LinkedRCombo({combo, sites, label, listId, onChange, compact=false}) {
  const {values, ordinary}=splitCombo(combo)
  const [ordinaryText,setOrdinaryText]=useState(null)
  const siteNames=Object.keys(sites)

  function changeValue(site, value) {
    const updated={...values,[site]:value}
    const complete=siteNames.every(name=>updated[name]?.trim())
    const remaining=complete ? ordinary.filter(part=>!belongsToLinkedSites(part,sites)) : ordinary
    onChange([...remaining,...Object.entries(updated).filter(([,text])=>text.trim()).map(([name,text])=>name+'='+text)])
  }

  return <div className="linked-r-combo" aria-label={label}>
    {Object.entries(sites).map(([site,ports])=><Field key={site} label={compact?`${site} 取值`:`${label} · ${site} 取值`}>
      <input className="mono" value={values[site]||''} maxLength={3980} list={listId+site}
        placeholder={ports.map(({port})=>`[*:${port}]`).join('、')}
        onChange={event=>changeValue(site,event.target.value)}/>
    </Field>)}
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
  if (!choice) return <p className="muted">{catalog.preserved?'已填的取值可在「逐条核对」查看。':'当前原片段没有可批量使用的拆法。'}</p>
  return <section className="linked-r-batch" aria-label="批量拆分">
    <Field label="选择拆法"><select aria-label="选择拆法" value={choice.retained_fragment} disabled={saving||busy} onChange={event=>{
      setSelected(event.target.value);setReport(null)
    }}>
      {catalog.options.map(option=><option key={option.retained_fragment} value={option.retained_fragment}>
        匹配 {option.matching} 条 · {catalog.near_site} 保留 {option.retained_fragment}
      </option>)}
    </select></Field>
    <div className="linked-r-split-preview">
      <div><strong>{catalog.near_site} 保留</strong><Mol smiles={choice.retained_fragment} compact monochrome substituent/></div>
      <div><strong>{catalog.far_site} 取值示例</strong><Mol smiles={choice.far_fragment} compact monochrome substituent/></div>
    </div>
    {choice.hydrogen>0&&<small>{choice.hydrogen} 条短片段以氢作为 {catalog.far_site} 的取值。</small>}
    {choice.bridged>0&&<small>{choice.bridged} 条保留与 {choice.other_sites.join('、')} 的连接。</small>}
    <button type="button" className="button secondary" disabled={saving||busy||Boolean(report)} onClick={apply}>
      {busy?'正在逐条回拼…':'按这个拆法批量填写'}
    </button>
    {error&&<p className="field-error" role="alert">{error}</p>}
    {report&&<div className="linked-r-batch-report" role="status">
      已回拼通过并填入 {report.applied} 条{report.preserved?`，保留已填 ${report.preserved} 条`:''}。
      {report.pending.length>0&&<details className="inline-details"><summary>待核对 {report.pending.length} 条</summary>
        <ul>{report.pending.map(row=><li key={row.id}>{row.id} · {row.reason}</li>)}</ul>
      </details>}
    </div>}
  </section>
}

export function LinkedRDialog({group, splitPath, hasClaimRestrictions, onClose, onSave, onFullRules}) {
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
        <div className="linked-r-overview">
          <Mol smiles={group.core} atoms={anchor==null?null:[anchor]} xSites={group.x_sites??Number(Boolean(group.x1))}
            alt="当前通式" compact monochrome/>
          {manual&&<LinkedRGuide sites={sites} listId={listId} options={linkedROptions(draft)} onHighlight={setAnchor} compact/>}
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
          {original.length>0&&<details className="inline-details"><summary>查看拆分前的片段</summary>
            <div className="linked-r-original">{original.map((part,index)=><div key={index}>
              <Mol smiles={part} alt="拆分前的片段" compact monochrome substituent/><code>{part}</code>
            </div>)}</div>
          </details>}
          <small className="muted">按图下的端点编号填写片段 SMILES。</small>
          <LinkedRCombo key={`${allowed}:${current[0]}`} combo={current[1]} sites={sites} listId={listId} label={label} compact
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

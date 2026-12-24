import React, { useEffect, useState } from 'react'
import { Pencil } from 'lucide-react'
import { api } from '../../../services/api'
import { Field, Mol } from '../../../components/WorkbenchUi'

export const linkedRValue = /^(R[1-9][0-9]*)=(.+)$/
const portPattern = /\[(?:\d+)?\*:(\d+)\]/g
const hydrogenPattern = /^(?:\[H\]\[\*:\d+\]|\[\*:\d+\]\[H\])$/
const directBondPattern = /^\[\*:\d+\]([-=#]?)\[\*:\d+\]$/
const bondNames = {SINGLE:'单键', DOUBLE:'双键', TRIPLE:'三键', AROMATIC:'芳香键'}

export function isHydrogenSmiles(value) {
  return Boolean(value && hydrogenPattern.test(value.trim()))
}

export function directBondLabel(value) {
  const match=value?.trim().match(directBondPattern)
  if(!match) return null
  return match[1]==='='?'双键直连':match[1]==='#'?'三键直连':'单键直连'
}

const linkedRSitesCache = new Map()
const linkedRSitesPending = new Map()
const MAX_LINKED_R_CACHE = 128

function fetchLinkedRSites(core) {
  if (linkedRSitesCache.has(core)) return Promise.resolve(linkedRSitesCache.get(core))
  if (linkedRSitesPending.has(core)) return linkedRSitesPending.get(core)
  const request = api('/structure/linked-r?'+new URLSearchParams({smiles:core}))
    .then(({sites, site_labels, chain, graph, components})=>{
      const value = {core,sites,siteLabels:site_labels||{},chain:chain||[],graph,components:components||[]}
      if (linkedRSitesCache.size >= MAX_LINKED_R_CACHE) linkedRSitesCache.delete(linkedRSitesCache.keys().next().value)
      linkedRSitesCache.set(core, value)
      return value
    })
    .catch(error=>({core,error:error.message}))
    .finally(()=>{linkedRSitesPending.delete(core)})
  linkedRSitesPending.set(core, request)
  return request
}

export function useLinkedRSites(core) {
  const cached = core && linkedRSitesCache.has(core) ? linkedRSitesCache.get(core) : null
  const [response, setResponse] = useState(cached)
  useEffect(()=>{
    if (!core || !/\[(?:\d+)?\*:\d+\]/.test(core)) return
    if (linkedRSitesCache.has(core)) {
      setResponse(linkedRSitesCache.get(core))
      return
    }
    let active = true
    const timer = setTimeout(()=>{
      fetchLinkedRSites(core).then(value=>{if (active) setResponse(value)})
    },170)
    return ()=>{active=false;clearTimeout(timer)}
  },[core])
  return cached || (response?.core === core ? response : null)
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

export function splitCombo(combo) {
  const values = {}
  const ordinary = []
  for (const part of combo) {
    const match = part.match(linkedRValue)
    if (match) values[match[1]]=match[2]
    else ordinary.push(part)
  }
  return {values,ordinary}
}

export function fragmentOwners(part) {
  return [...part.matchAll(portPattern)].map(match=>'R'+match[1])
}

export function belongsToLinkedSites(part,sites) {
  const owners=fragmentOwners(part)
  return owners.length>0&&owners.every(owner=>Object.hasOwn(sites,owner))
}

function LinkedSitePreview({value, site}) {
  if (!value?.trim()) return <div className="linked-site-preview empty">尚未填写</div>
  if (isHydrogenSmiles(value)) return <div className="linked-site-preview"><span className="chip">氢 (H)</span></div>
  if (directBondLabel(value)) return <div className="linked-site-preview"><span className="chip">{directBondLabel(value)}</span></div>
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
      const direct=ports.length===2&&ports.every(port=>port.bond_type==='SINGLE')
      const orders=direct&&ports.every(port=>port.atom_index!=null)&&!/^C\d+-C\d+$/.test(display)?['-','=','#']:['-']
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
        {direct&&<div className="linked-r-site-actions">
          {orders.map(symbol=>{
            const text=`[*:${ports[0].port}]${symbol}[*:${ports[1].port}]`
            return <button key={symbol} type="button" className="text-button"
              aria-label={`${display} 设为${directBondLabel(text)}`}
              onClick={()=>changeValue(site,text)}>{directBondLabel(text)}</button>
          })}
        </div>}
        {compact&&reusable.length>0&&<div className="linked-reuse-row">
          <small className="muted">复用已填片段：</small>
          <div className="linked-reuse-thumbs">
            {reusable.map((item, idx)=><button type="button" key={item} className="linked-reuse-btn"
              title="点击直接复用此片段" onClick={()=>changeValue(site, item)}>
              {isHydrogenSmiles(item) ? <span>氢 (H)</span> : directBondLabel(item) ? <span>{directBondLabel(item)}</span>
                : <Mol smiles={item} compact monochrome substituent alt={`${display} 已有片段 ${idx+1}`}/>}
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

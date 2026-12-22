import React from 'react'
import { Mol } from './common'
import './BatchDrawing.css'

export default function AssignmentFragment({term, labels, rings, ring:variant}) {
  const ring=variant||rings?.[term]
  if(ring)return <div className="drawing-term" title="含共享原子。此处预览连接方式，逐条构型见保存后的取代基核对表。">
    <strong>{ring.label}{ring.stereo&&' · ('+ring.stereo+')'}</strong><Mol compact monochrome substituent smiles={ring.figure} alt={ring.label+' 取值图'}/>
  </div>
  const linked = /^(R\d+)=(.+)$/.exec(term)
  if (/^X\d+=/.test(term)) return <span>{term}</span>
  const value = linked ? linked[2] : term
  const sites = linked ? [linked[1]] : [...value.matchAll(/\[(?:\d+)?\*:(\d+)\]/g)].map(m=>'R'+m[1])
  const label = sites.map(site=>labels?.[site] || site).join('、')
  const bond = /^\[\*:\d+\]([-=#]?)\[\*:\d+\]$/.exec(value)
  const short = /^\[\*:\d+\]$/.test(value) ? '不存在'
    : /^(?:\[H\]\[\*:\d+\]|\[\*:\d+\]\[H\])$/.test(value) ? '氢'
    : bond ? ({'=':'双键','#':'三键'}[bond[1]] || '单键')+'直连' : null
  return <div className="drawing-term" title={linked?label+"="+value:term}>
    <strong>{label}</strong>
    {short ? <span>{short}</span> : <Mol compact monochrome substituent smiles={value} alt={label+' 取值图'}/>}
  </div>
}

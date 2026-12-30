import React from 'react'
import { Mol } from '../../../components/WorkbenchUi'
import '../drawing/BatchDrawing.css'

// Keys are the complete assignment terms, scoped to this preview only.
export const PreviewText = React.createContext(/** @type {Readonly<Record<string, string>>} */ ({}))

export default function AssignmentFragment({term, labels, rings, ring:variant}) {
  const text = React.useContext(PreviewText)[term]
  const ring=variant===undefined?rings?.[term]:variant
  const adjacent=ring?.kind==='adjacent'
  if(ring)return <div className="drawing-term" title={adjacent?'包含相邻的两个母核原子及原键，波浪标记连接其余母核。':'含共享原子。此处预览连接方式，逐条构型见保存后的取代基核对表。'}>
    <strong>{ring.label}{ring.stereo&&' · ('+ring.stereo+')'}{!!ring.configurations?.length&&' · '+ring.configurations.join('、')}</strong><Mol compact monochrome substituent smiles={ring.figure} alt={ring.label+' 取值图'}/>
    {!!ring.end_labels?.length&&<small>从左到右接 {ring.end_labels.join('、')}</small>}
  </div>
  const linked = /^(R\d+)=(.+)$/.exec(term)
  if (/^X\d+=/.test(term)) return <span>{term}</span>
  const value = linked ? linked[2] : term
  const sites = linked ? [linked[1]] : [...value.matchAll(/\[(?:\d+)?\*:(\d+)\]/g)].map(m=>'R'+m[1])
  const label = sites.map(site=>labels?.[site] || site).join('、')
  if (text)
    return (
      <div className="drawing-term">
        <strong>{label}</strong>
        <span className="ws-atom-text">{text}</span>
      </div>
    )
  const bond = /^\[\*:\d+\]([-=#]?)\[\*:\d+\]$/.exec(value)
  const short = /^\[\*:\d+\]$/.test(value) ? '不存在'
    : /^(?:\[H\]\[\*:\d+\]|\[\*:\d+\]\[H\])$/.test(value) ? '氢'
    : bond ? ({'=':'双键','#':'三键'}[bond[1]] || '单键')+'直连' : null
  return <div className="drawing-term">
    <strong>{label}</strong>
    {short&&<span>{short}</span>}
    {short!=='不存在'&&<Mol compact monochrome substituent smiles={value} alt={label+' 取值图'}/>}
  </div>
}

import React from 'react'
import { ValueFigure } from '../ValueFigure'
import { simpleFragmentName } from '../../formulas/FormulaSubstituents'

export function valueName(item) {
  const ring=item.ring
  if(!ring)return item.text||simpleFragmentName(item.value)
  const stereo=ring.stereo?'('+ring.stereo+')':ring.configurations?.join('、')
  return stereo?ring.label+' · '+stereo:ring.label
}

export default function Value({item}) {
  const ends=item.ring?.end_labels
  const label=ends?.length===2&&ends[0]!==ends[1]
    ? ends.map((name,i)=>{
        const configured=item.ring.configurations.find(s=>s.startsWith(name+' ('))
        return (i?'右 ':'左 ')+(configured||name)
      }).join(' · ')
    : valueName(item)
  return <div className="ws-value">
      {(item.ring ||
        !item.text ||
        ['single_bond', 'double_bond', 'triple_bond', 'hydrogen', 'repeat_zero'].includes(item.kind)) && (
        <ValueFigure item={item} alt="完整取代基" />
      )}
      {label &&
        (item.text && !item.ring && ['atom', 'fragment'].includes(item.kind) ? (
          <span className="ws-atom-text">{label}</span>
        ) : (
          <small>{label}</small>
        ))}
    {!item.ring&&item.sites.length>1&&<small>联合连接</small>}
  </div>
}

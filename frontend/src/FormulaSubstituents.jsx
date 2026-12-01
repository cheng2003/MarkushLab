import React, { useState } from 'react'
import { Field, Mol } from './common'
import { linkedRValue } from './LinkedRChoices'

const sitePattern = /\[(?:\d+)?\*:(\d+)\]/g
const atomVariablePattern = /^X\d+=/
const simpleFragments = new Map([
  ['[*]', '不存在'],
  ['[H][*]', '氢'], ['[*][H]', '氢'],
  ['F[*]', '氟'], ['[*]F', '氟'], ['Cl[*]', '氯'], ['[*]Cl', '氯'],
  ['Br[*]', '溴'], ['[*]Br', '溴'], ['I[*]', '碘'], ['[*]I', '碘'],
  ['C[*]', '甲基'], ['[*]C', '甲基'], ['CC[*]', '乙基'], ['[*]CC', '乙基'],
  ['O[*]', '羟基'], ['[*]O', '羟基'], ['CO[*]', '甲氧基'], ['[*]OC', '甲氧基'],
  ['CCO[*]', '乙氧基'], ['[*]OCC', '乙氧基'],
  ['FC(F)(F)[*]', '三氟甲基'], ['[*]C(F)(F)F', '三氟甲基'],
])

export default function FormulaSubstituents({ combinations, assignment, moleculeId, xSites = 0, draftFragments = [], siteLabels = null }) {
  const siteName = site => siteLabels?.[String(site)] || `R${site}`
  const [choice,setChoice] = useState(assignment ? 'assigned' : '0')
  const parts = (choice==='assigned' ? assignment : combinations[Number(choice)]) ?? []
  const comboLabel = xSites?'查看整组组合':'查看取代基组合'
  const atomLabels = Array.from({length:xSites}, (_, index) => 'X' + (index + 1))
  const atomValues = new Map(parts.filter(part=>atomVariablePattern.test(part)).map(part=>part.split('=')))
  const fragments = parts.filter(part=>!atomVariablePattern.test(part)).map(part=>{
    const linked=part.match(linkedRValue)
    if (linked) return {smiles:linked[2],sites:[Number(linked[1].slice(1))],linked:true}
    const smiles=part
    const sites = [...smiles.matchAll(sitePattern)].map(match=>Number(match[1])).sort((a,b)=>a-b)
    return {smiles,sites,name:simpleFragments.get(smiles.replace(sitePattern,'[*]'))}
  }).sort((a,b)=>(a.sites[0]??Infinity)-(b.sites[0]??Infinity))
  const hasFragmentDrawing = fragments.some(fragment => !fragment.name)
  const endOrders = new Map(draftFragments.map(fragment=>[fragment.smiles,fragment.end_order]))

  return <section className="formula-substituents" aria-label="通式取代基">
    <details className="formula-substituent-details">
      <summary>{xSites ? atomLabels.join('、') + ' 与取代基的整组组合' : '整组取代基组合'} · {combinations.length} 组</summary>
      <div className="formula-substituent-body">
        {xSites>0&&<p className="muted">CH 表示带一个氢的碳，C、N、O、S 为相应元素，氢数按同组连接和价态确定。不存在的 R 位不引入额外原子。各组之间不可交叉组合。</p>}
        {(assignment||combinations.length>0)&&<Field label={comboLabel}><select aria-label={comboLabel} value={choice}
          onChange={event=>setChoice(event.target.value)}>
          {assignment&&<option value="assigned">分子 {moleculeId} 的{xSites?'整组取值':'取代基'}</option>}
          {combinations.map((_,index)=><option key={index} value={String(index)}>第 {index+1} 组允许组合</option>)}
        </select></Field>}
        {xSites>0&&<p><strong>{atomLabels.map(label=>label+' = '+(atomValues.get(label)||'待核对')).join('，')}</strong></p>}
        {fragments.length ? <>
          <ul className="substituent-grid">
            {fragments.map(({smiles,sites,name,linked},index)=>{
              const position = sites.map(siteName).join('、') || '待核对'
              const endOrder = linked ? null : endOrders.get(smiles) || (sites.length === 2 ? sites : null)
              return <li key={index} className={'substituent'+(name?'':' with-structure')+(sites.length>1?' bridge':'')}>
                <strong>{position}</strong>
                {name ? <span>{name}</span> : <>
                  <Mol smiles={smiles} compact monochrome substituent alt={`${position} 的取代基结构`}/>
                  {sites.length>1&&endOrder&&<small className="muted">波浪线端自左至右连接 {endOrder.map(siteName).join('、')}</small>}
                </>}
              </li>
            })}
          </ul>
          {hasFragmentDrawing&&<small className="muted">{fragments.some(fragment=>fragment.linked)
            ? '相连 R 位的每个波浪线端对应的连接位置见草稿正文。' : '波浪线标出片段接回通式的位置。'}</small>}
          <details className="structure-smiles">
            <summary>取代基 SMILES</summary>
            {fragments.map(({smiles},index)=><code className="smiles" key={index}>{smiles}</code>)}
          </details>
        </> : <small className="muted">{assignment||combinations.length?'当前组合无取代片段。':'暂无允许组合。'}</small>}
      </div>
    </details>
  </section>
}

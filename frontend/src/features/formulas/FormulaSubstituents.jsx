import React, { useState } from 'react'
import { ChevronDown, ZoomIn } from 'lucide-react'
import { Field, Modal, Mol } from '../../components/WorkbenchUi'
import { ValueFigure } from '../substituents/ValueFigure'
import { linkedRValue } from '../substituents/linked/LinkedRSites'

const sitePattern = /\[(?:\d+)?\*:(\d+)\]/g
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

export function simpleFragmentName(smiles) {
  const bond=smiles.match(/^\[\*:\d+\]([-=#]?)\[\*:\d+\]$/)
  if (bond) return bond[1]==='='?'双键直连':bond[1]==='#'?'三键直连':'单键直连'
  return simpleFragments.get(smiles.replace(sitePattern,'[*]'))
}

/**
 * @typedef {Readonly<Record<string, string>>} DisplayText
 * @param {string} part
 * @param {DisplayText} displayText
 */
function describePart(part, displayText) {
  const atom=part.match(/^(X\d+)=(.+)$/)
  if (atom) return {atom:atom[1],name:atom[2],smiles:part,sites:[]}
  const linked=part.match(linkedRValue)
  const smiles=linked ? linked[2] : part
  const sites=linked ? [Number(linked[1].slice(1))]
    : [...smiles.matchAll(sitePattern)].map(match=>Number(match[1])).sort((a,b)=>a-b)
  return { smiles, sites, name: displayText[part] || simpleFragmentName(smiles), linked: Boolean(linked) }
}

/**
 * @param {string[][]} combinations
 * @param {(site: number) => string} siteName
 * @param {DisplayText} displayText
 */
function listedValues(combinations, siteName, displayText) {
  const groups=new Map()
  for (const parts of combinations) {
    for (const part of parts) {
      const { atom, sites, name } = describePart(part, displayText)
      if (!atom&&!sites.length) return []
      const key=atom || sites.map(site=>`R${site}`).join(',')
      if (!groups.has(key))
        groups.set(key, { key, label: atom || sites.map(siteName).join('、'), values: new Map() })
      // Equal short labels may have different attachment bonds. Count the original terms.
      groups.get(key).values.set(part, name)
    }
  }
  return [...groups.values()]
    .sort((a, b) => a.key.localeCompare(b.key, 'en', { numeric: true }))
    .map(({ key, label, values }) => {
      const names = [...values.values()]
      const countOnly = values.size > 5 || names.some((name) => !name) || new Set(names).size < values.size
      return { key, label, text: countOnly ? values.size + ' 项' : names.join('、') }
    })
}

/**
 * @param {{combinations: string[][], assignment?: string[], moleculeId?: string,
 *   draftFragments?: {smiles: string, end_order?: number[]}[], siteLabels?: DisplayText|null,
 *   hasAtoms?: boolean, displayText?: DisplayText}} props
 */
export default function FormulaSubstituents({
  combinations,
  assignment,
  moleculeId,
  draftFragments = [],
  siteLabels = null,
  hasAtoms = false,
  displayText = {},
}) {
  const siteName = /** @param {number} site */ (site) => siteLabels?.[String(site)] || `R${site}`
  const [zoom,setZoom] = useState(null)
  const listed = listedValues(combinations, siteName, displayText)
  const [choice,setChoice] = useState(assignment ? 'assigned' : '0')
  const parts = (choice==='assigned' ? assignment : combinations[Number(choice)]) ?? []
  const fragments = parts
    .map((part) => describePart(part, displayText))
    .sort((a, b) => (a.sites[0] ?? Infinity) - (b.sites[0] ?? Infinity))
  const hasFragmentDrawing = fragments.some(fragment => !fragment.name)
  const endOrders = new Map(draftFragments.map(fragment=>[fragment.smiles,fragment.end_order]))

  return <section className="formula-substituents" aria-label={hasAtoms?'通式变量':'通式取代基'}>
    <details className="formula-substituent-details">
      <summary className="listed-values" title="查看取值组合与片段">
        <small>{listed.length?'已列取值':'查看取值'}</small>
        {listed.map(({key,label,text})=><span key={key}><b>{label}</b>{text}</span>)}
        <ChevronDown size={15} aria-hidden="true"/>
      </summary>
      <div className="formula-substituent-body">
        {(assignment||combinations.length>0)&&<Field label={`取值组合（${combinations.length} 组）`}><select aria-label="查看取代基组合" value={choice}
          onChange={event=>setChoice(event.target.value)}>
          {assignment&&<option value="assigned">分子 {moleculeId} 的取代基</option>}
          {combinations.map((_,index)=><option key={index} value={String(index)}>第 {index+1} 组允许组合</option>)}
        </select></Field>}
        {fragments.length ? <>
          <ul className="substituent-grid">
            {fragments.map(({smiles,sites,name,linked,atom},index)=>{
              const position = atom || sites.map(siteName).join('、') || '待核对'
              const endOrder = linked ? null : endOrders.get(smiles) || (sites.length === 2 ? sites : null)
              return <li key={index} className={'substituent'+(name?'':' with-structure')+(sites.length>1?' bridge':'')}>
                <strong>{position}</strong>
                {name ? <span>{name}</span> : <>
                  <button className="fragment-zoom" type="button" aria-haspopup="dialog" aria-label={`放大 ${position} 的取代基`}
                    onClick={()=>setZoom({smiles,position,endOrder})}>
                            <ValueFigure item={{ value: smiles }} alt={position + ' 的取代基结构'} />
                    <ZoomIn size={16}/>
                  </button>
                  {sites.length>1&&endOrder&&<small className="muted">波浪线端自左至右连接 {endOrder.map(siteName).join('、')}</small>}
                </>}
              </li>
            })}
          </ul>
          {hasFragmentDrawing&&<small className="muted">{fragments.some(fragment=>fragment.linked)
            ? '相连 R 位的每个波浪线端对应的连接位置见草稿正文。' : '波浪线标出片段接回通式的位置。'}</small>}
          <details className="structure-smiles">
            <summary>{hasAtoms?'X 位与取代基 SMILES':'取代基 SMILES'}</summary>
            {fragments.map(({smiles},index)=><code className="smiles" key={index}>{smiles}</code>)}
          </details>
        </> : <small className="muted">{assignment||combinations.length?'当前组合无取代片段。':'暂无允许组合。'}</small>}
      </div>
    </details>
    {zoom&&<Modal title={zoom.position+' 取代基'} onClose={()=>setZoom(null)} wide>
      <div className="scheme-original">
        <Mol smiles={zoom.smiles} monochrome substituent alt={zoom.position+' 取代基放大图'}/>
        {zoom.endOrder?.length>1&&<p>波浪线端自左至右连接 {zoom.endOrder.map(siteName).join('、')}</p>}
        <code className="smiles">{zoom.smiles}</code>
      </div>
    </Modal>}
  </section>
}

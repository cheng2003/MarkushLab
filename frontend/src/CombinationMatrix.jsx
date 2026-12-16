import React, {useState} from 'react'
import {Mol} from './common'
import './CombinationMatrix.css'

const portPattern = /\[(?:\d+)?\*:(\d+)\]/g
const simpleNames = new Map([
  ['F[*]','氟'], ['Cl[*]','氯'], ['Br[*]','溴'], ['I[*]','碘'], ['C[*]','甲基'],
  ['CC[*]','乙基'], ['O[*]','羟基'], ['CO[*]','甲氧基'], ['CCO[*]','乙氧基'], ['[H][*]','氢'],
  ['[*]F','氟'], ['[*]Cl','氯'], ['[*]Br','溴'], ['[*]I','碘'], ['[*]C','甲基'],
  ['[*]CC','乙基'], ['[*]O','羟基'], ['[*]OC','甲氧基'], ['[*]OCC','乙氧基'], ['[*][H]','氢'],
])

function singlePort(term) {
  if (typeof term !== 'string' || /^(?:R\d+|X\d+)=/.test(term)) return null
  const ports = [...term.matchAll(portPattern)]
  return ports.length === 1 && (term.match(/\*/g) || []).length === 1 ? Number(ports[0][1]) : null
}

function valueLabel(term) {
  return simpleNames.get(term.replace(portPattern, '[*]')) || term
}

export function matrixData(groups, records, scope) {
  if (!Array.isArray(groups) || groups.length !== 1 || !Array.isArray(records) || !scope) return null
  const group = groups[0]
  if (!group?.core || group.sub_definitions?.length || group.x_sites || group.x1 ||
      group.atom_choices || Object.keys(group.partial_evidence || {}).length || /\bX\d+=/.test(group.core)) return null
  const core = group.core.split('|')[0].trim()
  const matches = [...core.matchAll(portPattern)]
  const sites = matches.map(m=>Number(m[1])).sort((a,b)=>a-b)
  if (sites.length !== 2 || sites[0] === sites[1] || (core.match(/\*/g) || []).length !== 2) return null
  // Only terminal scaffold ports are ordinary independent R sites.
  if (!matches.every(m=>{
    const before = core.slice(0,m.index)
    const after = core.slice(m.index + m[0].length)
    return (!before && !!after) || (!!before && !after) || (before.endsWith('(') && after.startsWith(')'))
  })) return null
  if (!group.assignments || typeof group.assignments !== 'object') return null
  const byId = new Map(records.filter(r=>r && r.id != null).map(r=>[String(r.id),r]))
  const rows = new Map(), cols = new Map(), cells = new Map()
  const pairKey = (a,b)=>JSON.stringify([a,b])
  const assignments = Object.entries(group.assignments)
  if (!assignments.length) return null
  for (const [id, parts] of assignments) {
    if (!Array.isArray(parts) || parts.length !== 2 || !byId.has(id)) return null
    const mapped = new Map(parts.map(p=>[singlePort(p),p]))
    if (mapped.size !== 2 || !sites.every(site=>mapped.has(site))) return null
    const a = mapped.get(sites[0]), b = mapped.get(sites[1])
    rows.set(a,a); cols.set(b,b)
    const key = pairKey(a,b)
    if (!cells.has(key)) cells.set(key,{a,b,ids:[],examples:[]})
    cells.get(key).ids.push(id)
  }
  if (rows.size < 2 || cols.size < 2 || rows.size > 6 || cols.size > 6) return null
  if (group.combinations != null) {
    const listed = new Set()
    for (const parts of group.combinations) {
      if (!Array.isArray(parts) || parts.length!==2) return null
      const mapped = new Map(parts.map(p=>[singlePort(p),p]))
      const key = pairKey(mapped.get(sites[0]),mapped.get(sites[1]))
      if (!cells.has(key)) return null
      listed.add(key)
    }
    if (listed.size!==cells.size) return null
  }
  // Scope witnesses are complete structures. Match their actual fragments to
  // observed values before assigning a matrix position.
  const unplaced = []
  for (const example of scope.matrix_examples ?? scope.extra_examples ?? []) {
    if (example.group !== group.name || !example.smiles) continue
    if (!Array.isArray(example.fragments)) { unplaced.push(example); continue }
    const mapped = new Map(example.fragments.map(p=>[singlePort(p),p]))
    const a = mapped.get(sites[0]), b = mapped.get(sites[1])
    if (mapped.size !== 2 || !rows.has(a) || !cols.has(b)) { unplaced.push(example); continue }
    const key = pairKey(a,b)
    if (!cells.has(key)) cells.set(key,{a,b,ids:[],examples:[]})
    const cell = cells.get(key)
    if (!cell.examples.some(e=>e.smiles === example.smiles)) cell.examples.push(example)
  }
  const extras = [...cells.values()].filter(c=>!c.ids.length && c.examples.length)
  const allAssigned = records.every(r=>r?.id != null && !r.problems?.length &&
    Object.hasOwn(group.assignments,String(r.id))) && byId.size === records.length
  const canLimit = extras.length > 0 && allAssigned && !scope.input_issue_count &&
    !(scope.missing_ids?.length || scope.unverified_ids?.length || scope.review?.length || scope.work_limited)
  return {group,sites,rows:[...rows.keys()],cols:[...cols.keys()],cells,byId,pairKey,extras,unplaced,canLimit}
}

export default function CombinationMatrix({data, scope, onLocate, limitsEnabled, onToggleLimits, limitsBusy}) {
  const [selection,setSelection] = useState(null)
  const [unplacedSelection,setUnplacedSelection] = useState(null)
  if (!data) return null
  const {group,sites,rows,cols,cells,byId,pairKey,extras,unplaced,canLimit} = data
  const chosen = cells.get(selection)
  const selected = chosen || extras[0] || [...cells.values()].find(c=>c.ids.length)
  const emptyLabel = scope.complete && scope.limited_groups?.includes(group.name) ? '未列入限定' : '未核定'
  const siteName = site=>group.site_labels?.[String(site)] || 'R'+site
  const pairLabel = c=>siteName(sites[0])+' '+valueLabel(c.a)+' · '+siteName(sites[1])+' '+valueLabel(c.b)
  const original = selected?.ids.length ? byId.get(selected.ids[0]) : null
  const witness = selected?.examples[0]
  const unplacedWitness = unplaced.find(e=>e.smiles === unplacedSelection)
  return <section className="cm-panel" aria-label="成文组合矩阵">
    <div className="cm-heading"><div><h3>成文组合矩阵</h3>
      <p>{group.name} · 按两个位点交叉查看</p></div>
      {limitsEnabled && <span className="cm-badge">已启用关联限定</span>}
    </div>
    <div className="cm-legend"><span><i className="cm-dot cm-source"/>输入编号</span>
      <span><i className="cm-dot cm-extra"/>成文额外结构</span>
      <span><i className="cm-dot cm-unknown"/>{emptyLabel}</span></div>
    <div className="cm-scroll">
      <table className="cm-table">
        <thead><tr><th scope="col">{siteName(sites[0])} / {siteName(sites[1])}</th>
          {cols.map(b=><th scope="col" key={b} title={b}>{valueLabel(b)}</th>)}</tr></thead>
        <tbody>{rows.map(a=><tr key={a}><th scope="row" title={a}>{valueLabel(a)}</th>
          {cols.map(b=>{
            const key = pairKey(a,b), cell = cells.get(key)
            const kind = cell?.ids.length ? 'source' : cell?.examples.length ? 'extra' : 'unknown'
            return <td key={b}><button type="button" className={'cm-cell cm-'+kind+(!unplacedWitness && selected===cell && cell?' cm-selected':'')}
              aria-pressed={Boolean(!unplacedWitness && cell && selected===cell)} disabled={!cell}
              onClick={()=>{setSelection(key);setUnplacedSelection(null)}}>
              {kind==='source' ? cell.ids.join('、') : kind==='extra' ? '额外结构' : emptyLabel}
            </button></td>
          })}</tr>)}</tbody>
      </table>
    </div>
    {unplaced.length>0 && <div className="cm-actions">
      <span>尚未定位到矩阵的额外示例</span>
      {unplaced.map((e,i)=><button type="button" key={e.smiles} aria-pressed={unplacedWitness===e}
        onClick={()=>setUnplacedSelection(e.smiles)}>示例 {i+1}</button>)}
    </div>}
    {unplacedWitness ? <div className="cm-detail">
      <div><strong>成文额外结构示例</strong><p>位点组合待核对</p><code>{unplacedWitness.smiles}</code></div>
      <Mol smiles={unplacedWitness.smiles} compact monochrome alt="未定位的额外结构示例"/>
    </div> : selected && <div className="cm-detail">
      <div><strong>{pairLabel(selected)}</strong>
        <p>{original ? '输入结构 · '+selected.ids.join('、') : '成文范围核算提供的额外结构示例'}</p>
        {original && onLocate && <div className="cm-actions">{selected.ids.map(id=>
          <button type="button" key={id} onClick={()=>onLocate(id)}>溯源 {id}</button>)}</div>}
      </div>
      <Mol smiles={original?.key || witness?.smiles} compact monochrome alt="所选组合结构"/>
    </div>}
    {scope.examples_limited && (!scope.matrix_examples || !scope.complete) &&
      <p className="cm-note">额外结构仅列出部分示例。空白位置仍待核定。</p>}
    {onToggleLimits && !limitsEnabled && canLimit && <div className="cm-limit">
      <button type="button" disabled={limitsBusy} onClick={()=>onToggleLimits(true)}>预览按已列组合收窄范围</button>
    </div>}
  </section>
}

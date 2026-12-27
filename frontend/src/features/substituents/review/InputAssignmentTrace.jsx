import React, {useEffect, useRef, useState} from 'react'
import {api, issueName, structureUrl} from '../../../services/api'
import {Busy, Mol} from '../../../components/WorkbenchUi'
import {TraceDecision} from './AssignmentDecisions'
import {simpleFragmentName} from '../../formulas/FormulaSubstituents'
import './InputAssignmentTrace.css'

const statusLabels = {
  rebuilt: '还原一致',
  rebuild_failed: '已保留取值，还原待核对',
  rebuild_mismatch: '还原与输入结构不一致',
  multiple_assignments: '存在多套通式分配',
  unassigned: '待分配通式',
  input_issue: '输入待确认',
}

const valueLabels = {hydrogen:'H', single_bond:'单键', double_bond:'双键', triple_bond:'三键',
  repeat_zero:'重复次数为 0', absent:'无该取代基'}
const coverageLabels = {
  covered:'命中已列组合',
  not_listed:'未命中已列组合',
  partial:'已列组合部分核算',
  pending:'覆盖待核算',
}
const draftCoverageLabels = {
  covered:'命中成文取值',
  missing:'未命中成文取值',
  unverified:'草稿覆盖分子待核对',
}

function FragmentDetail({term, label}) {
  if (term.kind!=='fragment' || !term.value || simpleFragmentName(term.value)) return null
  return <details>
    <summary>查看 {label} 片段图</summary>
    <Mol smiles={term.value} monochrome substituent alt={label+' 的片段结构'}/>
    <small className="muted">波浪线标示连接端。{term.term && term.term!==term.value && '相连变量的连接关系见草稿正文。'}</small>
  </details>
}

function Assignment({item, onHighlight}) {
  return <div>
    <strong>{item.group} · {statusLabels[item.status]}</strong>
    {item.reason&&<p>{item.reason}</p>}
    {!!item.missing_sites.length&&<p>待定义变量 {item.missing_sites.join('、')}</p>}
    {item.terms.length>0&&<ul>{item.terms.map((term,index)=>{
      const position = (term.atom_indices?.length ? term.atom_indices : term.attachment_atoms) || []
      return <li key={index}>
        <span>{term.sites.join('、')||'片段'}　{valueLabels[term.kind]||(term.kind==='fragment' && term.term)||term.value}</span>
        {term.alignment==='unique'&&position.length>0&&
          <button className="text-button" type="button" onClick={()=>onHighlight(position)}>高亮原分子位置</button>}
        {term.alignment==='ambiguous'&&<small> · 存在多个原子映射</small>}
        {term.alignment==='equivalent'&&<small> · {term.equivalence_reason==='adjacent_ring' ? '同一环有两种等价定位'
          : term.equivalence_reason==='local_branch'
          ? '对称等价，交换相同支链不改变取值' : '相同取值可对称互换'}</small>}
        {term.mapping_examples?.map((view,i)=>
          <button type="button" className="text-button" key={i}
            onClick={()=>onHighlight(view.atom_indices.length?view.atom_indices:view.attachment_atoms)}>位置 {i+1}</button>)}
        <FragmentDetail term={term} label={term.sites.join('、')}/>
        {term.alignment==='limit'&&<small> · 原子映射超出搜索上限</small>}
        {term.alignment==='unavailable'&&<small> · 原子映射待核对</small>}
      </li>
    })}</ul>}
    {!!item.sub_definitions?.length&&<details>
      <summary>查看子变量取值</summary>
      <ul>{item.sub_definitions.map(definition=><li key={definition.id}>
        <strong>{definition.variable}</strong>
        {definition.status==='ambiguous'&&' · 子变量位置有歧义'}
        {definition.status==='unresolved'&&' · 子变量无法还原父片段'}
        <div>父片段 <code>{definition.fragment}</code>　模板 <code>{definition.scaffold}</code></div>
        {definition.position_status==='parent_unresolved'&&<small>父片段位置待核对，暂不指定子变量的原子位置。</small>}
        <ul>{definition.values.map((value,index)=>{
          const position=definition.positions?.[index]
          const atoms=position?.atom_indices?.length?position.atom_indices:position?.attachment_atoms
          return <li key={value.name}>
            {value.name}　{value.kind==='hydrogen'?'H':value.value||'待核对'}
            {position?.alignment==='unique'&&!!atoms?.length&&<button type="button" className="text-button"
              onClick={()=>onHighlight(atoms)}>{value.kind==='hydrogen'?'高亮氢连接位置':'高亮原分子位置'}</button>}
            {position?.alignment==='ambiguous'&&<small> · 原子位置有歧义</small>}
            {position?.mapping_examples?.map((view,i)=><button type="button" className="text-button" key={i}
              onClick={()=>onHighlight(view.atom_indices.length?view.atom_indices:view.attachment_atoms)}>位置 {i+1}</button>)}
            {['limit','unavailable'].includes(position?.alignment)&&<small> · 原子位置待核对</small>}
            <FragmentDetail term={value} label={value.name}/>
          </li>
        })}</ul>
      </li>)}</ul>
    </details>}
  </div>
}

function EvidenceTerms({terms = []}) {
  const [expanded,setExpanded] = useState(false)
  if (!terms.length) return <small className="muted">无</small>
  return <div>
    <ul>{(expanded ? terms : terms.slice(0, 4)).map((term,index)=><li key={index}><code>{term}</code></li>)}</ul>
    {terms.length > 4 && <button type="button" className="text-button" onClick={()=>setExpanded(!expanded)}>
      {expanded ? '收起' : `展开全部 ${terms.length} 个片段`}
    </button>}
  </div>
}

function PartialEvidence({entries = []}) {
  const [expanded,setExpanded] = useState(false)
  if (!entries.length) return null
  return <div>
    <strong>拆分待核对</strong>
    {(expanded ? entries : entries.slice(0, 3)).map((entry,index)=><section key={`${entry.group}-${index}`}>
      <p><strong>{entry.group}</strong> · {entry.reason}</p>
      {!!entry.original_terms?.length&&<><small>原始完整片段</small><EvidenceTerms terms={entry.original_terms}/></>}
      <small>已识别片段</small><EvidenceTerms terms={entry.fragments}/>
      {!!entry.candidate_groups?.length&&<details>
        <summary>候选拆分（尚未采用） · {entry.candidate_groups.length} 组</summary>
        {entry.candidate_groups.map((terms,i)=><div key={i}>
          <small>候选 {i+1}</small><EvidenceTerms terms={terms}/>
        </div>)}
      </details>}
      {entry.candidates_truncated&&<small className="muted">候选搜索或展示已截断，仍需人工核对。</small>}
    </section>)}
    {entries.length > 3&&<button type="button" className="text-button" onClick={()=>setExpanded(!expanded)}>
      {expanded ? '收起' : `展开全部 ${entries.length} 条证据`}
    </button>}
  </div>
}

function sameAtoms(left, right) {
  return Array.isArray(left) && Array.isArray(right) && left.length === right.length && left.every((value, i) => value === right[i])
}

function quickValue(term, verified) {
  const raw = term.term || term.value
  const name = term.kind==='fragment' && term.value && simpleFragmentName(term.value)
  // The backend splits "R1=..." into the original term and a drawable value.
  // Use that exact value without inferring which end is left or right.
  return {raw, value:valueLabels[term.kind] || name || term.value || '待核对',
    fragment:verified && term.kind==='fragment' && !name && term.value}
}

export default function InputAssignmentTrace({path, line, refreshKey, onHighlight, activeAtoms, onDecide, busy, locate}) {
  const trace = useRef(null)
  const [opened,setOpened] = useState(false)
  const [result,setResult] = useState(null)
  const [error,setError] = useState('')
  const [retry,setRetry] = useState(0)
  // Open the requested row on an explicit trace. Ordinary row changes stay compact.
  useEffect(()=>{
    if (locate && trace.current) trace.current.open = true
  },[locate])
  useEffect(()=>{
    const controller = new AbortController()
    const {signal} = controller
    setResult(null)
    setError('')
    api(path,{signal}).then(value=>{
      if (value.source?.line!==line) throw new Error('返回的取值与当前输入行不匹配。')
      if (!signal.aborted) setResult(value)
    }).catch(err=>{if (!signal.aborted) setError(err.message)})
    return ()=>controller.abort()
  },[path, line, refreshKey, retry])

  function toggleHighlight(atoms) {
    if (!atoms?.length) return
    onHighlight(sameAtoms(activeAtoms, atoms) ? null : atoms)
  }

  const primary = result?.assignments?.length === 1 ? result.assignments[0] : null
  const items = []
  if (primary) {
    for (const term of primary.terms || []) {
      const atoms = (term.atom_indices?.length ? term.atom_indices : term.attachment_atoms) || []
      items.push({
        key: 't-' + term.term,
        label: term.sites.join('、') || '片段',
        ...quickValue(term, primary.status==='rebuilt'),
        atoms: term.alignment === 'unique' ? atoms : [],
        examples: term.mapping_examples || [],
        warn: ['ambiguous', 'limit', 'unavailable'].includes(term.alignment),
        sub: false,
      })
    }
    for (const def of primary.sub_definitions || []) {
      for (let i = 0; i < (def.values || []).length; i += 1) {
        const val = def.values[i]
        const pos = def.positions?.[i]
        const atoms = (pos?.atom_indices?.length ? pos.atom_indices : pos?.attachment_atoms) || []
        items.push({
          key: `s-${def.id}-${i}`,
          label: val.name,
          ...quickValue(val, def.status==='verified'),
          atoms: pos?.alignment === 'unique' ? atoms : [],
          examples: pos?.mapping_examples || [],
          warn: def.status !== 'verified' || (pos && pos.alignment !== 'unique'),
          sub: true,
        })
      }
    }
  }

  const quickItems=locate?items.filter(item=>item.sub||item.warn||item.examples.length):items
  return <>
    {result && (quickItems.length > 0 || result.status !== 'rebuilt') && <div className="trace-quick-bar" aria-label="当前分子变量映射">
      <div className="trace-quick-head">
        {(!locate||result.status!=='rebuilt'||result.issues?.length>0)&&<span className={'trace-status-dot ' + (result.status === 'rebuilt' && !result.issues?.length ? 'ok' : 'warn')}>
          {statusLabels[result.status] || result.status}
        </span>}
        {onHighlight && quickItems.some(item => item.atoms.length > 0) &&
          <small className="muted">点选高亮</small>}
        {quickItems.some(item => item.fragment) && <small className="muted">波浪线标示连接端</small>}
        {onHighlight && activeAtoms?.length > 0 &&
          <button type="button" className="text-button" onClick={()=>onHighlight(null)}>清除高亮</button>}
      </div>
      {quickItems.length > 0 && <div className="trace-chip-list">
        {quickItems.map(item => {
          const clickable = item.atoms.length > 0
          const active = clickable && sameAtoms(activeAtoms, item.atoms)
          return <span key={item.key} className={'trace-chip-group' + (item.sub ? ' sub' : '')}>
            <button type="button" disabled={!clickable} aria-pressed={active}
              className={'trace-chip' + (item.fragment ? ' with-fragment' : '') + (active ? ' active' : '') + (item.warn ? ' warn' : '')}
              title={item.raw||item.value}
              onClick={()=>toggleHighlight(item.atoms)}>
              <strong>{item.label}</strong>
              {item.fragment
                ? <img src={structureUrl(item.fragment, null, true, 0, true)} alt="片段结构"/>
                : <span>{item.value}</span>}
            </button>
            {item.examples.length > 0 && item.examples.map((view, idx) => {
              const viewAtoms = view.atom_indices?.length ? view.atom_indices : view.attachment_atoms
              return <button key={idx} type="button"
                aria-pressed={sameAtoms(activeAtoms, viewAtoms)}
                className={'trace-pos-btn' + (sameAtoms(activeAtoms, viewAtoms) ? ' active' : '')}
                onClick={()=>toggleHighlight(viewAtoms)}>位{idx+1}</button>
            })}
          </span>
        })}
      </div>}
    </div>}
    {error&&<p role="alert" className="field-error">取代基明细加载失败。{error}
      <button type="button" className="text-button" onClick={()=>setRetry(n=>n+1)}>重新加载明细</button>
    </p>}
    <details ref={trace} className="inline-details input-assignment-trace" onToggle={event=>setOpened(event.currentTarget.open)}>
      <summary>查看该分子的取代基明细</summary>
      {opened&&!result&&!error&&<Busy>正在核对原始结构与取值…</Busy>}
      {result&&<>
        <p>输入第 {line} 行 · {statusLabels[result.status]}</p>
        {coverageLabels[result.listed_coverage]&&<p>{coverageLabels[result.listed_coverage]}</p>}
        {draftCoverageLabels[result.draft_coverage]&&<p>{draftCoverageLabels[result.draft_coverage]}</p>}
        {result.issues?.map((issue,index)=><p className="field-error" key={index}>{issue.sites.join('、')} {issue.reason}</p>)}
        {result.problems.map(reason=><p key={reason}>{issueName[reason]||reason}</p>)}
        <TraceDecision trace={result} {...{line, onDecide, busy}}/>
        <PartialEvidence entries={result.partial_evidence}/>
        {result.assignments.map(item=><Assignment key={item.group} item={item} onHighlight={onHighlight}/>)}
        {result.previous_assignment&&<details>
          <summary>{result.previous_assignment.version_distance===1?'上一版本':'更早版本'}可还原的完整取值</summary>
          <Assignment item={result.previous_assignment} onHighlight={onHighlight}/>
        </details>}
        {activeAtoms?.length>0&&<Mol compact monochrome smiles={result.source.raw||result.source.key}
          atoms={activeAtoms} alt="原分子中的片段位置"/>}
      </>}
    </details>
  </>
}

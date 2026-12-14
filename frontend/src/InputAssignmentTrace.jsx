import React, {useEffect, useState} from 'react'
import {api, issueName} from './api'
import {Busy, Mol} from './common'

const statusLabels = {
  rebuilt: '回拼一致',
  rebuild_failed: '已保留取值，回拼待核对',
  rebuild_mismatch: '回拼与输入结构不一致',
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
  unverified:'成文覆盖待核对',
}

function Assignment({item, onHighlight}) {
  return <div>
    <strong>{item.group} · {statusLabels[item.status]}</strong>
    {item.reason&&<p>{item.reason}</p>}
    {!!item.missing_sites.length&&<p>待定义变量 {item.missing_sites.join('、')}</p>}
    {item.terms.length>0&&<ul>{item.terms.map((term,index)=>{
      const position = (term.atom_indices?.length ? term.atom_indices : term.attachment_atoms) || []
      return <li key={index}>
        <span>{term.sites.join('、')||'片段'}　{valueLabels[term.kind]||term.value}</span>
        {term.alignment==='unique'&&position.length>0&&
          <button className="text-button" type="button" onClick={()=>onHighlight(position)}>高亮原分子位置</button>}
        {term.alignment==='ambiguous'&&<small> · 存在多个原子映射</small>}
        {term.alignment==='equivalent'&&<small> · 相同取值可对称互换</small>}
        {term.mapping_examples?.map((view,i)=>
          <button type="button" className="text-button" key={i}
            onClick={()=>onHighlight(view.atom_indices.length?view.atom_indices:view.attachment_atoms)}>位置 {i+1}</button>)}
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
          </li>
        })}</ul>
      </li>)}</ul>
    </details>}
  </div>
}

export default function InputAssignmentTrace({path, line}) {
  const [opened,setOpened] = useState(false)
  const [result,setResult] = useState(null)
  const [error,setError] = useState('')
  const [highlight,setHighlight] = useState(null)
  useEffect(()=>{
    if (!opened || result) return
    let active = true
    setError('')
    api(path).then(value=>{if (active) setResult(value)})
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active = false}
  },[opened,path,result])

  return <details className="inline-details input-assignment-trace" onToggle={event=>setOpened(event.currentTarget.open)}>
    <summary>查看逐分子取值与追溯</summary>
    {opened&&!result&&!error&&<Busy>正在核对原始结构与取值…</Busy>}
    {error&&<p role="alert" className="field-error">{error}</p>}
    {result&&<>
      <p>输入第 {line} 行 · {statusLabels[result.status]}</p>
      {coverageLabels[result.listed_coverage]&&<p>{coverageLabels[result.listed_coverage]}</p>}
      {draftCoverageLabels[result.draft_coverage]&&<p>{draftCoverageLabels[result.draft_coverage]}</p>}
      {result.issues?.map((issue,index)=><p className="field-error" key={index}>{issue.sites.join('、')} {issue.reason}</p>)}
      {result.problems.map(reason=><p key={reason}>{issueName[reason]||reason}</p>)}
      {result.assignments.map(item=><Assignment key={item.group} item={item} onHighlight={setHighlight}/>)}
      {result.previous_assignment&&<details>
        <summary>{result.previous_assignment.version_distance===1?'上一版本':'更早版本'}可回拼的完整取值</summary>
        <Assignment item={result.previous_assignment} onHighlight={setHighlight}/>
      </details>}
      {highlight&&<Mol compact smiles={result.source.raw||result.source.key} atoms={highlight} alt="原分子中的片段位置"/>}
    </>}
  </details>
}

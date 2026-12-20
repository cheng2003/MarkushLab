import React from 'react'
import {ScanLine} from 'lucide-react'

export function transferPlan(records,groups,index,choice){
  const rows=records.filter(r=>r.key&&!r.problems.length)
  const byId=new Map(rows.map(r=>[r.id,r]))
  const valid=ids=>ids.map(id=>byId.get(id)).filter(Boolean)
  const assigned=new Set(groups.flatMap(g=>Object.keys(g.assignments)))
  const remaining=rows.filter(r=>!assigned.has(r.id))
  const members=valid(choice?choice.matched:Object.keys(groups[index]?.assignments||{}))
  const other=choice?[]:groups.flatMap((g,i)=>i===index?[]:valid(Object.keys(g.assignments)).slice(0,1))
  const exceptions=choice?valid([...new Set([...choice.ambiguous,...choice.unresolved.map(o=>o.id)])]):remaining
  return {assigned:rows.length-remaining.length,remaining,members,other,exceptions,rows}
}

export function DesignTransfer({plan,choice,choices,comparison,workspace,group}){
  const {members,exceptions,other,rows}=plan
  const {prefs,count,lock}=comparison
  const manual=!!prefs.lines?.length
  const {view,remember}=choices
  const useExisting=manual&&(!!lock.length||!!view.reuse)
  const across=!!view.across
  const base=view.base||''
  const linesOf=items=>items.map(r=>r.line)
  const extra=across&&!useExisting?other:[]
  const first=members[0]?.line||Number(base)
  const lines=useExisting?prefs.lines:
    [...new Set([first,...linesOf(exceptions),...linesOf(extra),...linesOf(members)].filter(Boolean))].slice(0,count)
  const source=choice?choice.name:extra.length?'跨组比较':group.name
  const label=exceptions.length?'对比待处理分子（'+exceptions.length+' 条）':
    useExisting?'比较已选代表分子':choice?'比较已匹配代表分子':extra.length?'比较跨组代表分子':'比较当前组代表分子'
  const selected=rows.find(r=>r.line===lines[0])
  const send=()=>comparison.transfer({lines,source,transferLines:linesOf(exceptions),useExisting})
  return <section className="ds-transfer" aria-label="转入代表分子">
    {manual&&<label>已有代表分子
      <select aria-label="已有代表分子" disabled={!!lock.length} value={useExisting?'reuse':'new'}
        onChange={e=>remember({reuse:e.target.value==='reuse'})}>
        <option value="new">另开本次比较，保留原选区</option>
        <option value="reuse">沿用原基准和手选的 {prefs.lines.length} 条</option>
      </select></label>}
    {!!lock.length&&<small>保留已锁定的基准和选区。请在原图解除锁定后再换基准。</small>}
    {!choice&&!exceptions.length&&!!other.length&&!useExisting&&<label>比较范围
      <select aria-label="比较范围" value={across?'all':'group'} onChange={e=>remember({across:e.target.value==='all'})}>
        <option value="group">仅当前组</option><option value="all">跨组比较</option>
      </select></label>}
    {!members.length&&!useExisting&&<label>没有已匹配分子，请指定基准
      <select aria-label="指定基准分子" value={base} onChange={e=>remember({base:e.target.value})}>
        <option value="">选择有效输入</option>
        {rows.map(r=><option key={r.line} value={r.line}>{r.id}</option>)}
      </select></label>}
    <button className="button secondary" disabled={workspace.busy||!selected||(!first&&!useExisting)}
      onClick={send}><ScanLine size={16}/>{label}</button>
  </section>
}

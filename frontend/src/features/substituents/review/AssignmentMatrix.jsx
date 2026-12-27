import Value from './VariableValue'
import {unassignedLabel} from './reviewReason'
import {needsAttention,exception,cellValue,checkConnection,reviewReason} from './reviewRows'
import {reviewLabels as statuses} from '../../../app/workspaceStatus'
import React, {useEffect,useMemo,useRef} from 'react'
import {LockKeyhole} from 'lucide-react'
import {issueName} from '../../../services/api'
import {Mol} from '../../../components/WorkbenchUi'

// Only collapse headers. Edits, source references and port order belong to the concrete formula.
function matrixColumns(columns,groups) {
  const positions=new Map(groups.filter(g=>g.attachment).map(g=>[g.name,g.attachment]))
  const result=new Map()
  for(const c of columns){
    const attachment=positions.get(c.group)
    const key=attachment?JSON.stringify([attachment.rule,c.slot,c.label]):c.key
    if(!result.has(key))result.set(key,{key:c.key,label:c.label,group:c.group,members:[]})
    const landing=attachment?.landing.filter((_,i)=>c.slot==='R'+attachment.rule.ends[i].site)
    result.get(key).members.push({...c,landing:landing?.length?landing:null})
  }
  return [...result.values()]
}

export default function Matrix({columns,groups,rows,byLine,byId,current,active,choose,scale,issues,references,changes}) {
  const scroll=useRef(null)
  const headers=useMemo(()=>matrixColumns(columns,groups),[columns,groups])
  useEffect(()=>{
    const panel=scroll.current
    const target=panel.querySelector('tr[aria-selected=true]')
    if(!target)return
    const top=target.offsetTop-panel.querySelector('thead').offsetHeight
    if(top<panel.scrollTop||target.offsetTop+target.offsetHeight>panel.scrollTop+panel.clientHeight)
      panel.scrollTop=top
  },[current.line,rows,scale])
  useEffect(()=>{
    const panel=scroll.current
    const cells=panel.querySelectorAll('thead th')
    const index=headers.findIndex(h=>h.members.some(c=>c.key===active))
    if(index<0)return
    const col=cells[index+(issues?3:2)]
    const fixed=cells[0].offsetWidth+cells[1].offsetWidth
    if(col.offsetLeft<panel.scrollLeft+fixed)panel.scrollLeft=index?col.offsetLeft-fixed:0
    else if(col.offsetLeft+col.offsetWidth>panel.scrollLeft+panel.clientWidth)
      panel.scrollLeft=col.offsetLeft+col.offsetWidth-panel.clientWidth
  },[active,headers,scale,issues])
  return <div className={'ws-table '+scale} ref={scroll}>
    <table aria-label="取代基结构矩阵">
      <thead><tr><th>编号</th><th>原始结构</th>{issues&&<th>{changes?.size?'核对原因':'待核原因'}</th>}
        {headers.map(h=><th key={h.key} className={h.members.some(c=>c.key===active)?'ws-active-column':undefined}>
          <strong>{h.label}</strong>{h.members.length>1?<small>{h.members.length} 种连接图</small>:
            references.has(h.group)&&<small title={h.group}>{references.get(h.group)}</small>}</th>)}</tr></thead>
      <tbody>{rows.map(row=>{
        const source=byLine.get(row.line)
        const select=()=>choose(row)
        const label=row.status==='unassigned'?unassignedLabel([row]):statuses[row.status]
        const reason=exception(row)||(checkConnection(row)?'外接键待核':row.stereo_only?'构型待核':
          ({ambiguous:'待选切法',unconfirmed:'待选切法',review:'待核对',invalid:'输入异常',unverified:'还原待核'})[row.status])
        return <tr key={row.line} aria-selected={current.line===row.line}>
          <td><button onClick={select} title={'原表第 '+row.line+' 行'}>{row.id||'行 '+row.line}{row.locked&&<LockKeyhole size={13}/>}
            {!issues&&needsAttention(row)&&<small className="v2-warn">{reason||label}</small>}</button></td>
          <td><button aria-label={'核对原图 '+row.line} onClick={select}><Mol compact smiles={source.key?source.raw||source.key:null} alt="原始结构"/></button></td>
          {issues&&<td><button onClick={select} className={needsAttention(row)?'v2-warn':undefined}>{exception(row)||label}
            {changes?.has(row.line)&&<small>{changes.get(row.line)}</small>}
            {issues&&<small>{(row.reasons[0]&&reviewReason(row.reasons[0],row))||issueName[source.problems[0]]||issueName[source.warnings?.[0]]}</small>}</button></td>}
          {headers.map(h=>{
            const matches=h.members.filter(c=>row.cells[c.key]?.length)
            const c=h.members.find(v=>row.missing.includes(v.key))||
              h.members.find(v=>row.candidate_groups.includes(v.group))||h.members[0]
            return <td key={h.key}>{matches.length?matches.flatMap(col=>row.cells[col.key].map((cell,i)=>
            <button key={col.key+'-'+i} aria-label={'核对 '+row.id+' '+col.label+' '+col.group} aria-pressed={current===row&&active===col.key}
              onClick={()=>choose(row,col.key,cell)}><Value item={cellValue(byId,cell)}/>
              {col.landing&&<small title={references.get(col.group)}>位置 {col.landing.join('、')}</small>}</button>)):
              <small>{row.missing.includes(c.key)?'未识别 · 待核对':!Object.keys(row.cells).length?'':
                row.candidate_groups.includes(c.group)?statuses[row.status]:
                Object.keys(row.cells).some(k=>k.split('/')[0]===c.key.split('/')[0])?'—':Object.keys(row.cells).length?<span className="ws-other" title="属于其他通式">—</span>:'—'}</small>}</td>
          })}
        </tr>
      })}</tbody>
    </table>
    {!rows.length&&<div className="ws-empty">没有符合筛选条件的输入。</div>}
  </div>
}

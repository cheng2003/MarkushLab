export const needsAttention=r=>!['verified','skipped'].includes(r.status)
export const exception=r=>r.disposition==='undo'?'已撤回':r.disposition==='excluded'?'已排除':null
export const ports=item=>[...item.value.matchAll(/\[\*:(\d+)\]/g)].map(m=>Number(m[1]))
export const isLinked=item=>/^R\d+=/.test(item.term)

export function cellValue(byId,cell) {
  const item=byId.get(cell?.id)
  return cell?.orientation?{...item,...cell.orientation}:item
}

const externalBondIssue='结构外接键与已定义 R 位不一致。'
export const checkConnection=r=>r.status==='review'&&r.rebuilt&&r.reasons.includes(externalBondIssue)
export function reviewReason(reason,row,group){
  if(reason==='有多种可回拼的归属，请确认各位置的取值。')return '多种拆分都能还原，请核对取代基位置。'
  if(reason===externalBondIssue&&checkConnection(row)){
    const source=row.groups?.length===1?row.groups[0]:null
    return group&&source?'已按「'+source+'」还原。本次试拆的外接键与 R 位不一致。':'已还原 · 外接键待核对'
  }
  return reason
}

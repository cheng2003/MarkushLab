export function unassignedLabel(rows){
  const group=rows.filter(r=>r.status==='unassigned')
  const pending=group.filter(r=>r.code==='ownership_pending').length
  return pending===0?'未匹配':pending===group.length?'归属未核完':'待分配'
}

export function reviewGuide(code,status){
  if(code==='ownership_pending')return ['归属未核完','请核对候选位置和连接端。归属核验尚未完成，不能据此判定母核不匹配。']
  if(code==='drawing_blocked')return ['通式连接待检查','先修正通式连接，再整批试算。']
  if(code==='calculation_failed')return ['程序异常','计算没有给出结论。重试后仍失败，请保留编号和报错交给维护人员。']
  if(['timeout','search_limited','mapping_limit'].includes(code))
    return ['搜索未完成','检查母核、缩小可变范围后重试。搜索达到限制，不能判定为不匹配。']
  if(['stereo_missing','stereo_conflict'].includes(code))
    return [code==='stereo_conflict'?'构型冲突':'母核构型待补全','对照原分子的手性和双键方向，再调整通式。']
  if(['ambiguous','unconfirmed'].includes(status))return ['已提取待拆','比较候选切口，逐段核对变量和连接端。']
  if(code==='former_drawing')return ['原通式已变','核对历史通式，恢复对应图或重新匹配。']
  if(code==='ambiguous_chain_length'||code==='ambiguous_assignment')return ['归属待核对','核对候选位置和链长，确认后重新试算。']
  if(code==='chemical_exclusion')return ['连接或取值不符','核对外接键、环和可变原子的限制。']
  if(code==='template_mismatch')return ['母核不匹配','对照原图和通式，检查固定骨架、外接位置和可变原子。']
  if(status==='incomplete'||code==='prior_unresolved')return ['尚无完整结论','核对已定位部分，再从通式设计重新试算。']
  return null
}

export function atomList(indices){
  return indices?.length?indices.map(i=>i+1).join('、'):'无'
}

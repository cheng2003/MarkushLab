// Reconstruction, variable assignment and text coverage can overlap.
// Keep server facts separate and retain an unknown count instead of inferring zero.
export function checkSummary({records,rows,check,counts,outcome,preview}) {
  const result=preview||outcome
  const drawing=result?.drawing_summary
  const scope=result?.draft_scope
  const inputs=rows?.length??records?.length
  const confirmed=counts?.verified
  const pending=check?.pending??(confirmed!=null&&inputs!=null?inputs-confirmed-(counts?.skipped||0):null)
  return {
    inputs:inputs??'—',
    restored:check?.restored??preview?.verified??result?.verified_ids?.length,
    applied:drawing?.applied,retained:drawing?.retained,
    confirmed,pending,covered:check?.covered??scope?.covered_ids?.length,
    complete:check?.complete??(!!scope?.complete&&!scope.work_limited),
  }
}

// A drawing exclusion applies only to that drawing, never to the whole claim.
export function splitMissing(ids=[],drawing){
  const excluded=new Set((drawing?.rows||[]).filter(r=>r.status==='excluded').map(r=>r.id))
  return {excluded:ids.filter(id=>excluded.has(id)),other:ids.filter(id=>!excluded.has(id))}
}

export function missingLabel(ids,drawing){
  const {excluded,other}=splitMissing(ids,drawing)
  return [other.length&&other.length+' 条未覆盖',excluded.length&&'本图已排除且未覆盖 '+excluded.length+' 条'].filter(Boolean).join(' · ')
}

export function reviewLabel(revision,result){
  if(!revision.reviewed_at)return '待确认'
  if(revision.stage!==1)return '已确认'
  const scope=result?.draft_scope
  const validation=result?.validation?.status??revision.validation_status
  const label=revision.reviewed_with_differences?'带差异确认':
    validation!=='verified'?'已确认 · 请核对差异':'已确认'
  const notes=[label]
  if(scope?.missing_ids?.length)notes.push(missingLabel(scope.missing_ids,result.drawing_summary))
  if(scope?.unverified_ids?.length)notes.push(scope.unverified_ids.length+' 条覆盖待核实')
  else if(scope&&(!scope.complete||scope.work_limited))notes.push('范围未核完')
  return notes.join(' · ')
}

export const reviewLabels={ownership:'归属未核完',verified:'还原一致',skipped:'已跳过构型',ambiguous:'拆分方式待确认',unconfirmed:'切分位置待确认',review:'细节待核对',
  unassigned:'未匹配',unverified:'还原异常',incomplete:'未核完',excluded:'已排除或撤回',invalid:'输入异常'}

// View state only. Keep stored unassigned rows and their original reason.
export function inputStatus(row) {
  return row.status==='unassigned'&&row.code==='ownership_pending'?'ownership':row.status
}

export function inReviewFilter(status,filter) {
  return filter==='out'?status==='unassigned':!['verified','skipped','invalid','unassigned'].includes(status)
}

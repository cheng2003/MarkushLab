function intersection(previous, values) {
  return previous?previous.filter(value=>values.includes(value)):values
}

// Keep whole-row option IDs. Never synthesize a set of R values in the browser.
export function resolveFragments(book, picks) {
  const possible=new Map(), chosen=new Map(), options=new Map()
  for(const pick of picks){
    const fragment=book?.fragments.find(f=>f.id===pick.fragment)
    const cut=fragment?.cuts.find(c=>c.id===pick.cut)
    if(!cut||chosen.has(pick.fragment)||!Array.isArray(pick.ids)||!pick.ids.length||
       new Set(pick.ids).size!==pick.ids.length)return null
    chosen.set(pick.fragment,pick)
    for(const id of pick.ids){
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      if(!values?.length)return null
      const overlap=intersection(possible.get(id),values)
      if(!overlap.length)return null
      possible.set(id,overlap)
    }
  }
  for(const [id,values] of possible)if(values.length===1)options.set(id,values[0])
  return {possible,chosen,options}
}

// Match the precedence in drawingSelection. An undo temporarily supersedes
// an exclusion, which should apply again if the undo is cancelled.
export function fragmentHolds({undo,excluded,individual,origins,choices,reserved}){
  return id=>{
    if(undo.has(id))return 'undo'
    if(excluded.has(id))return 'excluded'
    if(!individual.has(id))return choices.has(id)&&!reserved.has(id)?'adopted':''
    if(!individual.get(id))return 'held'
    if(origins.get(id)==='本轮手选')return 'manual'
    return origins.get(id)==='原式沿用'?'previous':'adopted'
  }
}

// A previous choice can be edited individually. Its batch eligibility is
// still determined by the server, even after the user clears that choice.
export function sourceState(row,held) {
  if(row.state==='excluded')return held(row.id)||'review'
  if(row.state!=='available'&&row.state!=='previous')return row.state
  return held(row.id)||row.state
}

export function revisedSource(row,state){
  return (row.state==='previous'||row.state==='excluded')&&row.state!==state
}

export function eligibility(item,cut,model,held) {
  const groups=new Map(),ids=[]
  for(const row of item.rows) {
    const id=row.id
    let why=sourceState(row,held)
    if(row.state==='available'&&why==='available'){
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      const compatible=values&&intersection(model.possible.get(id),values)
      why=!values?'different':!compatible.length?'conflict':
        model.options.has(id)?'adopted':compatible.length>1?'waiting':'available'
    }
    if(!groups.has(why))groups.set(why,[])
    groups.get(why).push(id)
    if(row.state==='available'&&(why==='available'||why==='waiting'))ids.push(id)
  }
  return {groups,ids}
}


export function joinGallery(book){
  const choices=new Map(book.fragments.map(f=>[f.id,f]))
  return book.gallery.map(f=>{
    const menu=choices.get(f.id)
    const rows=new Map(menu?.rows.map(r=>[r.id,r]))
    return {...f,cuts:menu?.cuts||[],rows:f.rows.map(r=>({...r,...rows.get(r.id)}))}
  }).sort((a,b)=>b.rows.length-a.rows.length||a.rows[0].line-b.rows[0].line)
}

export function sourceCut(item,row,choices,state=row.state){
  // The server maps the old cut, but does not expose batch options for
  // previous rows. Never reuse that cut to illustrate a new decision.
  if(revisedSource(row,state))return null
  const original=item.saved?.[row.saved]||item.cuts.find(c=>c.id===row.previous_cut)
  if(original)return original
  if(!choices.has(row.id))return null
  const hits=item.cuts.filter(c=>Object.hasOwn(c.options_by_id,row.id)&&
    c.options_by_id[row.id].includes(choices.get(row.id)))
  return hits.length===1?hits[0]:null
}

// Redo may lose rows to individual edits. It may never gain rows, or replace
// another segment constraint with an incompatible set of full options.
export function replayable(book,picks,restored,held){
  const item=book?.fragments.find(f=>f.id===restored?.fragment)
  const cut=item?.cuts.find(c=>c.id===restored.cut)
  if(!cut||!Array.isArray(restored.ids)||new Set(restored.ids).size!==restored.ids.length)return null
  const allowed=new Set(item.rows.filter(r=>r.state==='available'&&!held(r.id)).map(r=>r.id))
  const ids=restored.ids.filter(id=>allowed.has(id))
  const next={...restored,ids}
  return ids.length&&resolveFragments(book,[...picks,next])?next:null
}

function status(item,model,held){
  if(model.chosen.has(item.id))return '已选'
  if(item.openIds.size)return '待选择'
  if(item.rows.some(r=>['mapping','review','rebuild'].includes(sourceState(r,held))||
    (r.state==='available'&&!held(r.id)&&!model.options.has(r.id))))return '待核对'
  if(item.kind==='not_applicable')return '不适用'
  if(item.rows.every(r=>r.state==='protected'))return '已锁定'
  if(item.rows.every(r=>r.state==='adopted'))return '自动确定'
  return '已处理'
}


// Count a source once even when it participates in several variable groups.
// The set of pending rows is authoritative even if no gallery can be drawn.
export function previewScope(items,model,held,remaining,site=''){
  const pendingRows=new Set()
  const sources=new Set()
  const all=items.map(item=>{
    const openIds=new Set()
    if(!model.chosen.has(item.id)){
      for(const cut of item.cuts){
        for(const id of eligibility(item,cut,model,held).ids)openIds.add(id)
      }
    }
    const entry={...item,openIds}
    entry.state=status(entry,model,held)
    if(openIds.size){
      for(const id of openIds)if(remaining.has(id))pendingRows.add(id)
      for(const row of item.rows)sources.add(row.id)
    }
    return entry
  })
  const visible=all.filter(f=>!site||(site.includes(',')?site===f.sites.join(','):f.sites.includes(site)))
  const pending=visible.filter(f=>f.state==='待选择')
  const check=visible.filter(f=>f.state==='待核对')
  const completed=visible.filter(f=>!['待选择','待核对'].includes(f.state))
  return {all,visible,pending,check,completed,sources,pendingRows,
    pendingCount:all.filter(f=>f.openIds.size).length,
    other:[...remaining].filter(id=>!pendingRows.has(id)),
    reviewCount:all.filter(f=>f.state==='待核对').length}
}

// A display identifier is not a row key. Never merge malformed or duplicate input.
export function previewRows(records,{auto,protectedIds,excluded,undo,individual,choices,remaining,pending,summary,linked}){
  const automatic=new Set(auto), locked=new Set(protectedIds)
  const byLine=new Map(summary?.rows.map(row=>[row.line,row]))
  const problems=new Map(pending.map(row=>[row.id,row]))
  const counts=new Map()
  for(const {id} of records)counts.set(id,(counts.get(id)||0)+1)
  return records.map(({id,line,problems:invalid})=>{
    const bad=!!invalid?.length||!id||counts.get(id)>1
    const proof=byLine.get(line)
    const server=proof?.id===id?proof:null
    const previous=server?.retained||[]
    const issue=problems.get(id)
    const state=bad?'导入异常':undo.has(id)?'撤回示例':excluded.has(id)?'本图排除':
      individual.get(id)===''?'暂不采用':remaining.has(id)?(linked.has(id)?'需联选':'待选拆分'):
      choices.has(id)?'已选择':automatic.has(id)?'自动匹配':locked.has(id)?'受保护':
      issue?pendingCategory(issue.code):'待核对'
    return {line,id,state,protected:!bad&&locked.has(id),previous,review:server?.review,
      reason:bad?invalid?.join('、'):issue?.reason||issue?.code||server?.reason}
  })
}

export function pendingCategory(code){
  if(['timeout','search_limited','mapping_limit','alignment_limit'].includes(code))return '搜索未完成'
  if(code==='calculation_failed')return '计算失败'
  if(code==='drawing_blocked')return '通式待检查'
  if(['template_mismatch','chemical_exclusion'].includes(code))return '暂未匹配'
  return '原因待核对'
}

// Each call is scoped to one drawing job. Only a unique, valid source row and
// an identical machine-readable reason can share an existing pending task.
export function evidenceTasks(records,pending,issues){
  const sources=new Map(),byReason=new Map(),attached=new Map(),other=[]
  for(const row of records)sources.set(row.id,sources.has(row.id)?null:row)
  const tasks=new Map(pending.map(row=>[JSON.stringify([row.id,row.code]),row]))
  for(const entry of issues){
    const row=sources.get(entry.id)
    const known=row&&!row.problems?.length&&row.id&&Number.isInteger(row.line)&&
      (entry.line==null||entry.line===row.line)
    const key=JSON.stringify([entry.id,entry.reason])
    const stable=known&&!!entry.reason
    const task=stable&&tasks.get(key)
    if(task){
      if(!attached.has(task))attached.set(task,[])
      attached.get(task).push(entry)
      continue
    }
    if(stable&&byReason.has(key)){byReason.get(key).entries.push(entry);continue}
    const group={id:entry.id,line:entry.line??row?.line,reason:entry.reason,entries:[entry],source:known?row:null}
    if(stable)byReason.set(key,group)
    other.push(group)
  }
  return {attached,other}
}

// Trace only IDs in the current submission. Equal cuts do not imply equal origins.
export function selectionOrigins(selection,fragments,examples,taught,restored){
  const origins=new Map(), samples=new Map(), counts=new Map()
  const mark=(ids,label)=>{for(const id of ids||[])origins.set(id,label)}
  mark(fragments.keys(),'片段批选')
  mark(selection.position_pick?.ids,'位置批选')
  for(const batch of selection.batches||[])mark(batch.ids,'整批切法')
  mark(selection.learned_ids,'按规则填入')
  let batched=0
  for(const pick of selection.selections){
    for(const id of pick.ids){
      let label=origins.get(id)
      if(label)batched++
      else {
        const example=examples.get(id)
        if(example?.option===pick.option){
          label=example.previous?'原式沿用':'本轮手选'
          samples.set(id,pick.option)
        }else if(!restored&&taught.get(id)===pick.option)label='原式沿用'
        else label=restored?'暂存恢复，来源待核':'来源待核'
        origins.set(id,label)
      }
      counts.set(label,(counts.get(label)||0)+1)
    }
  }
  return {origins,samples,counts,batched}
}

function intersection(previous, values) {
  return previous?previous.filter(value=>values.includes(value)):values
}

// Keep whole-row option IDs. Never synthesize a set of R values in the browser.
export function resolveFragments(book, picks) {
  const possible=new Map(), chosen=new Map(), options=new Map()
  for(const pick of picks){
    const fragment=book?.fragments.find(f=>f.id===pick.fragment)
    const cut=fragment?.cuts.find(c=>c.id===pick.cut)
    if(!cut||chosen.has(pick.fragment))return null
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

export function eligibility(item,cut,model,held) {
  const groups=new Map(),ids=[]
  for(const row of item.rows) {
    const id=row.id
    let why=row.state
    if(why==='available'){
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      const compatible=values&&intersection(model.possible.get(id),values)
      why=held(id)||(!values?'different':!compatible.length?'conflict':
        model.options.has(id)?'adopted':compatible.length>1?'waiting':'available')
    }
    if(!groups.has(why))groups.set(why,[])
    groups.get(why).push(id)
    if(why==='available'||why==='waiting')ids.push(id)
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

function status(item,model,held){
  if(model.chosen.has(item.id))return '已选'
  if(item.openIds.size)return '待选择'
  if(item.rows.some(r=>['mapping','review','rebuild'].includes(r.state)||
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

import { fragmentLabels, originLabels, pendingCode, rowLabels, withheld } from './drawingStatus.js'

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

export function fragmentHolds({undo,excluded,individual,originCodes,choices,reserved}){
  return id=>{
    const hold=withheld(id,undo,excluded)
    if(hold)return hold
    if(!individual.has(id))return choices.has(id)&&!reserved.has(id)?'adopted':''
    if(!individual.get(id))return 'held'
    const origin=originCodes.get(id)
    return origin==='manual'||origin==='previous'?origin:'adopted'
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
  if(model.chosen.has(item.id))return 'chosen'
  if(item.openIds.size)return 'pending'
  if(item.rows.some(r=>['mapping','review','rebuild'].includes(sourceState(r,held))||
    (r.state==='available'&&!held(r.id)&&!model.options.has(r.id))))return 'review'
  if(item.kind==='not_applicable')return 'not_applicable'
  if(item.rows.every(r=>r.state==='protected'))return 'protected'
  if(item.rows.every(r=>r.state==='adopted'))return 'automatic'
  return 'done'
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
    entry.status=status(entry,model,held)
    entry.state=fragmentLabels[entry.status]
    if(openIds.size){
      for(const id of openIds)if(remaining.has(id))pendingRows.add(id)
      for(const row of item.rows)sources.add(row.id)
    }
    return entry
  })
  const visible=all.filter(f=>!site||(site.includes(',')?site===f.sites.join(','):f.sites.includes(site)))
  const pending=visible.filter(f=>f.status==='pending')
  const check=visible.filter(f=>f.status==='review')
  const completed=visible.filter(f=>!['pending','review'].includes(f.status))
  return {all,visible,pending,check,completed,sources,pendingRows,
    pendingCount:all.filter(f=>f.openIds.size).length,
    other:[...remaining].filter(id=>!pendingRows.has(id)),
    reviewCount:all.filter(f=>f.status==='review').length}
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
    const code=bad?'invalid':withheld(id,undo,excluded)||(
      individual.get(id)===''?'held':remaining.has(id)?(linked.has(id)?'linked':'pending'):
      choices.has(id)?'selected':automatic.has(id)?'automatic':locked.has(id)?'protected':
      issue?pendingCode(issue.code):'review')
    return {line,id,code,state:rowLabels[code],protected:!bad&&locked.has(id),previous,review:server?.review,
      reason:bad?invalid?.join('、'):issue?.reason||issue?.code||server?.reason}
  })
}

export function pendingCategory(code){
  return rowLabels[pendingCode(code)]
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
  const originCodes=new Map(), samples=new Map(), counts=new Map()
  const mark=(ids,code)=>{for(const id of ids||[])originCodes.set(id,code)}
  mark(fragments.keys(),'fragment')
  mark(selection.position_pick?.ids,'position')
  for(const batch of selection.batches||[])mark(batch.ids,'batch')
  mark(selection.learned_ids,'learned')
  let batched=0
  for(const pick of selection.selections){
    for(const id of pick.ids){
      let code=originCodes.get(id)
      if(code)batched++
      else {
        const example=examples.get(id)
        if(example?.option===pick.option){
          code=example.previous?'previous':'manual'
          samples.set(id,pick.option)
        }else if(!restored&&taught.get(id)===pick.option)code='previous'
        else code=restored?'restored':'unverified'
        originCodes.set(id,code)
      }
      counts.set(code,(counts.get(code)||0)+1)
    }
  }
  const origins=new Map([...originCodes].map(([id,code])=>[id,originLabels[code]]))
  return {originCodes,origins,samples,counts,batched}
}

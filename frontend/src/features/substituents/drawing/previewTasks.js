import { fragmentLabels, originLabels, pendingCode, rowLabels, withheld } from './drawingStatus.js'

/** @import * as Drawing from './drawingTypes.js' */

/**
 * @typedef {keyof typeof originLabels} OriginCode
 * @typedef {keyof typeof rowLabels} RowCode
 * @typedef {keyof typeof fragmentLabels} FragmentCode
 * @typedef {Drawing.SourceRow['state'] | Exclude<ReturnType<Drawing.Held>, ''>} SourceState
 * @typedef {SourceState | 'different' | 'conflict' | 'waiting'} Eligibility
 * @typedef {Drawing.GalleryItem & Drawing.Fragment} GalleryEntry
 * @typedef {{id: string, line: number, problems?: string[]}} InputRow
 * @typedef {{id: string, code: string, reason?: string}} PendingTask
 * @typedef {{id: string, line?: number, reason?: string, sites?: string[]}} Evidence
 * @typedef {{id: string, line?: number, reason?: string, entries: Evidence[], source: InputRow | null}} EvidenceGroup
 */

/**
 * @param {string[] | undefined} previous
 * @param {string[]} values
 */
function intersection(previous, values) {
  return previous?previous.filter(value=>values.includes(value)):values
}

// Keep whole-row option IDs. Never synthesize a set of R values in the browser.
/**
 * @param {Drawing.FragmentBook | null} book
 * @param {Drawing.FragmentPick[]} picks
 * @returns {Drawing.FragmentModel | null}
 */
export function resolveFragments(book, picks) {
  /** @type {Map<string, string[]>} */
  const possible=new Map()
  /** @type {Map<string, Drawing.FragmentPick>} */
  const chosen=new Map()
  /** @type {Drawing.Choices} */
  const options=new Map()
  for(const pick of picks){
    const fragment=book?.fragments.find(f=>f.id===pick.fragment)
    const cut=fragment?.cuts.find(c=>c.id===pick.cut)
    if(!cut||chosen.has(pick.fragment)||!Array.isArray(pick.ids)||!pick.ids.length||
       new Set(pick.ids).size!==pick.ids.length)return null
    chosen.set(pick.fragment,pick)
    const previous = new Set(fragment?.rows?.filter((r) => r.reselectable).map((r) => r.id))
    for (const id of pick.ids) {
      if (previous.has(id) && pick.replace_previous !== true) return null
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      if(!values||!values.length)return null
      const overlap=intersection(possible.get(id),values)
      if(!overlap.length)return null
      possible.set(id,overlap)
    }
  }
  for(const [id,values] of possible)if(values.length===1)options.set(id,values[0])
  return {possible,chosen,options}
}

/**
 * @param {Pick<Drawing.DecisionState, 'undo' | 'excluded' | 'individual'> & {
 *   originCodes: ReadonlyMap<string, OriginCode>, choices: Drawing.Choices, reserved: Set<string>
 * }} state
 * @returns {Drawing.Held}
 */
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

// The server exposes only verified old batches. The checkbox changes the
// proposed scope, not the individual decisions or the saved result.
/**
 * @param {GalleryEntry[]} original
 * @param {Drawing.Held} held
 * @param {Drawing.FragmentModel} model
 * @param {boolean} enabled
 */
export function replacementScope(original, held, model, enabled) {
  /** @type {Set<string>} */
  const available = new Set()
  if (!original.some((item) => item.rows.some((row) => row.reselectable))) {
    return { items: original, held, available }
  }
  const items = original.map((item) => ({
    ...item,
    rows: item.rows.map((row) => {
      if (!row.reselectable || row.state !== 'previous') return row
      if (!model.chosen.has(item.id) && !model.possible.has(row.id) && held(row.id) === 'previous') {
        available.add(row.id)
      }
      if (!model.options.has(row.id) && !(enabled && available.has(row.id))) return row
      return { ...row, state: /** @type {const} */ ('available'), saved: undefined, previous_cut: undefined }
    }),
  }))
  /** @type {Drawing.Held} */
  const remaining = (id) => (enabled && available.has(id) ? '' : held(id))
  return { items, held: remaining, available }
}

/**
 * @param {Drawing.SourceRow} row
 * @param {Drawing.Held} held
 * @returns {SourceState}
 */
export function sourceState(row,held) {
  if(row.state==='excluded')return held(row.id)||'review'
  if(row.state!=='available'&&row.state!=='previous')return row.state
  return held(row.id)||row.state
}

/**
 * @param {Drawing.SourceRow} row
 * @param {SourceState} state
 */
export function revisedSource(row,state){
  return (row.state==='previous'||row.state==='excluded')&&row.state!==state
}

/**
 * @param {Drawing.Fragment} item
 * @param {Drawing.Cut} cut
 * @param {Drawing.FragmentModel} model
 * @param {Drawing.Held} held
 */
export function eligibility(item,cut,model,held) {
  /** @type {Map<Eligibility, string[]>} */
  const groups=new Map()
  const ids=[]
  for(const row of item.rows) {
    const id=row.id
    /** @type {Eligibility} */
    let why=sourceState(row,held)
    if(row.state==='available'&&why==='available'){
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      const compatible=values?intersection(model.possible.get(id),values):[]
      why=!values?'different':!compatible.length?'conflict':
        model.options.has(id)?'adopted':compatible.length>1?'waiting':'available'
    }
    const group=groups.get(why)
    if(group)group.push(id)
    else groups.set(why,[id])
    if(row.state==='available'&&(why==='available'||why==='waiting'))ids.push(id)
  }
  return {groups,ids}
}


/** @param {Drawing.FragmentBook & {gallery: Drawing.GalleryItem[]}} book */
export function joinGallery(book){
  const choices=new Map(book.fragments.map(f=>[f.id,f]))
  return book.gallery.map(f=>{
    const menu=choices.get(f.id)
    const rows=new Map(menu?.rows.map(r=>[r.id,r]))
    return {...f,cuts:menu?.cuts||[],rows:f.rows.map(r=>({...r,...rows.get(r.id)}))}
  }).sort((a,b)=>b.rows.length-a.rows.length||a.rows[0].line-b.rows[0].line)
}

/**
 * @param {GalleryEntry} item
 * @param {Drawing.SourceRow} row
 * @param {Drawing.Choices} choices
 * @param {SourceState} [state]
 */
export function sourceCut(item,row,choices,state=row.state){
  // Never reuse a prior cut to illustrate a new individual decision.
  if(revisedSource(row,state))return null
  const original=(row.saved&&item.saved?.[row.saved])||item.cuts.find(c=>c.id===row.previous_cut)
  if(original)return original
  const option=choices.get(row.id)
  if(option===undefined)return null
  const hits=item.cuts.filter(c=>Object.hasOwn(c.options_by_id,row.id)&&
    c.options_by_id[row.id].includes(option))
  return hits.length===1?hits[0]:null
}

// Redo may lose rows to individual edits. It may never gain rows, or replace
// another segment constraint with an incompatible set of full options.
/**
 * @param {Drawing.FragmentBook | null} book
 * @param {Drawing.FragmentPick[]} picks
 * @param {Drawing.FragmentPick | undefined} restored
 * @param {Drawing.Held} held
 * @returns {Drawing.FragmentPick | null}
 */
export function replayable(book,picks,restored,held){
  if(!restored)return null
  const item=book?.fragments.find(f=>f.id===restored.fragment)
  if(!item)return null
  const cut=item.cuts.find(c=>c.id===restored.cut)
  if(!cut||!Array.isArray(restored.ids)||new Set(restored.ids).size!==restored.ids.length)return null
  const allowed = new Set(
    item.rows
      .filter(
        (r) =>
          (r.state === 'available' && !held(r.id)) ||
          (restored.replace_previous && r.reselectable && held(r.id) === 'previous'),
      )
      .map((r) => r.id),
  )
  const ids=restored.ids.filter(id=>allowed.has(id))
  const next={...restored,ids}
  return ids.length&&resolveFragments(book,[...picks,next])?next:null
}

/**
 * @param {GalleryEntry} item
 * @param {ReadonlySet<string>} openIds
 * @param {Drawing.FragmentModel} model
 * @param {Drawing.Held} held
 * @returns {FragmentCode}
 */
function status(item,openIds,model,held){
  if(model.chosen.has(item.id))return 'chosen'
  if(openIds.size)return 'pending'
  if(item.rows.some(r=>['mapping','review','rebuild'].includes(sourceState(r,held))||
    (r.state==='available'&&!held(r.id)&&!model.options.has(r.id))))return 'review'
  if(item.kind==='not_applicable')return 'not_applicable'
  if(item.rows.every(r=>r.state==='protected'))return 'protected'
  if(item.rows.every(r=>r.state==='adopted'))return 'automatic'
  return 'done'
}


// Count a source once even when it participates in several variable groups.
// The set of pending rows is authoritative even if no gallery can be drawn.
/**
 * @param {GalleryEntry[]} items
 * @param {Drawing.FragmentModel} model
 * @param {Drawing.Held} held
 * @param {ReadonlySet<string>} remaining
 * @param {string} [site]
 */
export function previewScope(items,model,held,remaining,site=''){
  /** @type {Set<string>} */
  const pendingRows=new Set()
  /** @type {Set<string>} */
  const sources=new Set()
  const all=items.map(item=>{
    /** @type {Set<string>} */
    const openIds=new Set()
    if(!model.chosen.has(item.id)){
      for(const cut of item.cuts){
        for(const id of eligibility(item,cut,model,held).ids)openIds.add(id)
      }
    }
    const code=status(item,openIds,model,held)
    if(openIds.size){
      for(const id of openIds)if(remaining.has(id))pendingRows.add(id)
      for(const row of item.rows)sources.add(row.id)
    }
    return {...item,openIds,status:code,state:fragmentLabels[code]}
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
/**
 * @param {InputRow[]} records
 * @param {Pick<Drawing.DecisionState, 'undo' | 'excluded' | 'individual'> & {
 *   auto: string[], protectedIds: string[], choices: Drawing.Choices, remaining: Set<string>,
 *   pending: PendingTask[], linked: Set<string>,
 *   summary?: {rows: {line: number, id: string, retained: string[], review: boolean, reason: string}[]} | null
 * }} state
 */
export function previewRows(records,{auto,protectedIds,excluded,undo,individual,choices,remaining,pending,summary,linked}){
  const automatic=new Set(auto), locked=new Set(protectedIds)
  const byLine=new Map(summary?.rows.map(row=>[row.line,row]))
  const problems=new Map(pending.map(row=>[row.id,row]))
  /** @type {Map<string, number>} */
  const counts=new Map()
  for(const {id} of records)counts.set(id,(counts.get(id)||0)+1)
  return records.map(({id,line,problems:invalid})=>{
    const bad=!!invalid?.length||!id||(counts.get(id)||0)>1
    const proof=byLine.get(line)
    const server=proof?.id===id?proof:null
    const previous=server?.retained||[]
    const issue=problems.get(id)
    /** @type {RowCode} */
    const code=bad?'invalid':withheld(id,undo,excluded)||(
      individual.get(id)===''?'held':remaining.has(id)?(linked.has(id)?'linked':'pending'):
      choices.has(id)?'selected':automatic.has(id)?'automatic':locked.has(id)?'protected':
      issue?pendingCode(issue.code):'review')
    return {line,id,code,state:rowLabels[code],protected:!bad&&locked.has(id),previous,review:server?.review,
      reason:bad?invalid?.join('、'):issue?.reason||issue?.code||server?.reason}
  })
}

/** @param {string} code */
export function pendingCategory(code){
  return rowLabels[pendingCode(code)]
}

// Each call is scoped to one drawing job. Only a unique, valid source row and
// an identical machine-readable reason can share an existing pending task.
/**
 * @param {InputRow[]} records
 * @param {PendingTask[]} pending
 * @param {Evidence[]} issues
 */
export function evidenceTasks(records,pending,issues){
  /** @type {Map<string, InputRow | null>} */
  const sources=new Map()
  /** @type {Map<string, EvidenceGroup>} */
  const byReason=new Map()
  /** @type {Map<PendingTask, Evidence[]>} */
  const attached=new Map()
  /** @type {EvidenceGroup[]} */
  const other=[]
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
      const entries=attached.get(task)
      if(entries)entries.push(entry)
      else attached.set(task,[entry])
      continue
    }
    const existing=stable&&byReason.get(key)
    if(existing){existing.entries.push(entry);continue}
    const group={id:entry.id,line:entry.line??row?.line,reason:entry.reason,entries:[entry],source:known?row:null}
    if(stable)byReason.set(key,group)
    other.push(group)
  }
  return {attached,other}
}

// Trace only IDs in the current submission. Equal cuts do not imply equal origins.
/**
 * @param {Drawing.PreviewSelection} selection
 * @param {Drawing.Choices} fragments
 * @param {Drawing.DecisionState['examples']} examples
 * @param {Drawing.Choices} taught
 * @param {boolean} restored
 */
export function selectionOrigins(selection,fragments,examples,taught,restored){
  /** @type {Map<string, OriginCode>} */
  const originCodes=new Map()
  /** @type {Drawing.Choices} */
  const samples=new Map()
  /** @type {Map<OriginCode, number>} */
  const counts=new Map()
  /** @type {(ids: Iterable<string> | undefined, code: OriginCode) => void} */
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

import { withheld } from './drawingStatus.js'

/** @import * as Drawing from './drawingTypes.js' */

/** @param {Drawing.Family[]} families */
export function initialChoices(families) {
  /** @type {Drawing.Choices} */
  const selected = new Map()
  for (const family of families) {
    for (const id of family.ids) {
      const matches = family.options.filter(option=>option.suggested_ids?.includes(id))
      if (matches.length===1) selected.set(id,matches[0].key)
    }
  }
  return selected
}

/**
 * @param {Drawing.DraftChoices} left
 * @param {Drawing.DraftChoices} right
 */
export function sameChoices(left, right) {
  /** @type {(a: string[], b: string[]) => boolean} */
  const same = (a,b)=>{
    if (a.length!==b.length) return false
    const values = new Set(b)
    return a.every(id=>values.has(id))
  }
  const current = new Map(left.individual)
  return JSON.stringify(left.fragment_picks||[])===JSON.stringify(right.fragment_picks||[]) &&
    JSON.stringify(left.fragment_redo||[])===JSON.stringify(right.fragment_redo||[]) &&
    JSON.stringify(left.batches||[])===JSON.stringify(right.batches||[]) &&
    same(left.learned_ids||[],right.learned_ids||[]) && left.position===right.position && same(left.excluded_ids,right.excluded_ids) &&
    same(left.undo_ids,right.undo_ids) && current.size===right.individual.length &&
    right.individual.every(([id,option])=>current.get(id)===option)
}

// A trial and all its explicit edits form one snapshot. Looking at a different
// position must not mutate it or turn a suggestion into an individual choice.
/** @param {Drawing.SelectionInput} input */
export function drawingSelection({
  excluded, undo, individual, fragments, batches, plans, families, learned, auto, lock, instruction,
}) {
  /** @param {string} id */
  const available = id => !withheld(id, undo, excluded)
  const batchIds=new Set(batches.flatMap(b=>b.ids.filter(id=>plans.get(b.strategy)?.options_by_id[id])))
  /** @param {Drawing.Plan} p */
  const matching = p => Object.keys(p.options_by_id).filter(id=>
    available(id)&&!individual.has(id)&&!fragments.reserved.has(id)&&!batchIds.has(id))
  const excludedIds = [...excluded].filter(id=>withheld(id, undo, excluded)==='excluded')
  // Share the same precedence rules between rendering and a one-click preflight.
  // Individual decisions (including a deliberate deferral) always win.
  /** @param {Drawing.Plan | null} [selected] */
  function resolvePosition(selected) {
    const affected = selected ? matching(selected) : []
    /** @type {Drawing.Choices} */
    const choices = new Map(selected ? affected.map(id=>[id,selected.options_by_id[id]]) : [])
    for(const [id,option] of fragments.options)choices.set(id,option)
    /** @type {Drawing.Batch[]} */
    const active = []
    for (const {strategy,ids} of batches) {
      const plan=plans.get(strategy)
      if(!plan)continue
      const applied=ids.filter(id=>available(id)&&!individual.has(id)&&!fragments.reserved.has(id)&&!choices.has(id)&&plan.options_by_id[id])
      if(applied.length)active.push({strategy,ids:applied})
      for(const id of applied)choices.set(id,plan.options_by_id[id])
    }
    for (const [id,option] of individual) {
      if (option) choices.set(id,option)
    }
    /** @type {Drawing.DrawingChoice[]} */
    const selections = []
    for (const family of families) {
      for (const option of family.options) {
        const ids = family.ids.filter(id=>available(id)&&choices.get(id)===option.key)
        if (ids.length) selections.push({family:family.key,option:option.key,ids})
      }
    }
    const manual = selections.reduce((sum,item)=>sum+item.ids.length,0)
    /** @type {Drawing.PreviewSelection} */
    const selection = {selections,excluded_ids:excludedIds,undo_ids:[...undo],lock:lock&&manual>0,instruction}
    if(selected&&affected.length)selection.position_pick={strategy:selected.id,ids:affected}
    if(fragments.active)selection.fragment_picks=fragments.picks
    if(active.length)selection.batches=active
    const applied=[...learned].filter(available)
    if(applied.length)selection.learned_ids=applied
    return {affected,choices,manual,count:auto.filter(available).length+manual,selection}
  }
  return { available, matching, excludedIds, resolvePosition }
}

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
 * A receipt is untrusted JSON. Never collapse duplicate IDs into a Set or
 * Map before checking uniqueness, even when the lengths look correct.
 * @param {string[]} left
 * @param {string[]} right
 */
function sameIds(left, right) {
  if (!Array.isArray(left)||!Array.isArray(right)||left.length!==right.length) return false
  const ids = new Set(left)
  if (ids.size!==left.length) return false
  for (const id of right) {
    if (typeof id!=='string'||!id||!ids.delete(id)) return false
  }
  return true
}

/** @param {Drawing.DraftChoices['individual']} rows */
function individualChoices(rows) {
  if (!Array.isArray(rows)) return null
  /** @type {Drawing.Choices} */
  const choices = new Map()
  for (const row of rows) {
    if (!Array.isArray(row)||row.length!==2) return null
    const [id,option] = row
    if (typeof id!=='string'||!id||typeof option!=='string'||choices.has(id)) return null
    choices.set(id,option)
  }
  return choices
}

/**
 * Action order matters for undo/redo. ID order within each action does not.
 * A fragment can participate only once across both stacks. Different
 * fragments can legitimately constrain the same molecule.
 * @param {Drawing.DraftChoices} left
 * @param {Drawing.DraftChoices} right
 */
function sameHistory(left,right) {
  const a = left.batches===undefined?[]:left.batches
  const b = right.batches===undefined?[]:right.batches
  if (!Array.isArray(a)||!Array.isArray(b)||a.length!==b.length) return false
  const batched = new Set()
  for (const [index,batch] of a.entries()) {
    const other = b[index]
    if (!batch||!other||Object.keys(batch).length!==2||Object.keys(other).length!==2||
      typeof batch.strategy!=='string'||!batch.strategy||batch.strategy!==other.strategy||
      !sameIds(batch.ids,other.ids)||!batch.ids.length) return false
    for (const id of batch.ids) {
      if (batched.has(id)) return false
      batched.add(id)
    }
  }
  const fragments = new Set()
  for (const key of /** @type {const} */ (['fragment_picks','fragment_redo'])) {
    const picks = left[key]===undefined?[]:left[key]
    const others = right[key]===undefined?[]:right[key]
    if (!Array.isArray(picks)||!Array.isArray(others)||picks.length!==others.length) return false
    for (const [index,pick] of picks.entries()) {
      const other = others[index]
      if (
        !pick ||
        !other ||
        pick.replace_previous !== other.replace_previous ||
        Object.keys(pick).length !== (pick.replace_previous === true ? 4 : 3) ||
        Object.keys(other).length !== (other.replace_previous === true ? 4 : 3) ||
        typeof pick.fragment !== 'string' ||
        !pick.fragment ||
        pick.fragment !== other.fragment ||
        typeof pick.cut !== 'string' ||
        !pick.cut ||
        pick.cut !== other.cut ||
        fragments.has(pick.fragment) ||
        !sameIds(pick.ids, other.ids) ||
        !pick.ids.length
      )
        return false
      fragments.add(pick.fragment)
    }
  }
  return true
}

/**
 * @param {Drawing.DraftChoices} left
 * @param {Drawing.DraftChoices} right
 */
export function sameChoices(left, right) {
  if (!left||!right||left.position!==right.position||
      !sameIds(left.excluded_ids,right.excluded_ids)||!sameIds(left.undo_ids,right.undo_ids)||
      !sameIds(left.manual_ids===undefined?[]:left.manual_ids,right.manual_ids===undefined?[]:right.manual_ids)||
      !sameIds(left.suspended_manual_ids===undefined?[]:left.suspended_manual_ids,right.suspended_manual_ids===undefined?[]:right.suspended_manual_ids)||
      !sameIds(left.learned_ids===undefined?[]:left.learned_ids,right.learned_ids===undefined?[]:right.learned_ids)||
      !sameHistory(left,right)) return false
  const current = individualChoices(left.individual)
  const expected = individualChoices(right.individual)
  if (!current||!expected||current.size!==expected.size) return false
  for (const [id,option] of expected) if (current.get(id)!==option) return false
  return true
}

// A trial and all its explicit edits form one snapshot. Looking at a different
// position must not mutate it or turn a suggestion into an individual choice.
/** @param {Drawing.SelectionInput} input */
export function drawingSelection({
  excluded, undo, individual, fragments, batches, plans, families, learned, auto, lock, instruction, examples, restored,
}) {
  /** @param {string} id */
  const available = id => !withheld(id, undo, excluded)
  const batchIds=new Set(batches.flatMap(b=>b.ids.filter(id=>plans.get(b.strategy)?.options_by_id[id])))
  /** @param {Drawing.Plan} p */
  const matching = p => Object.keys(p.options_by_id).filter(id=>
    available(id)&&!individual.has(id)&&!fragments.reserved.has(id)&&!batchIds.has(id))
  // Redo preserves a fragment's original scope even when the position is
  // restored from a scratch. Only an explicit position choice may replace it.
  const undone = new Set(fragments.redo?.flatMap(pick=>pick.ids))
  const excludedIds = [...excluded].filter(id=>withheld(id, undo, excluded)==='excluded')
  // Share the same precedence rules between rendering and a one-click preflight.
  // Individual decisions (including a deliberate deferral) always win.
  /** @param {Drawing.Plan | null} [selected] */
  function resolvePosition(selected, explicit = false) {
    const affected = selected ? matching(selected).filter(id=>explicit||!undone.has(id)) : []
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
    const confirmed = selections.flatMap(({ids,option})=>ids.filter(id=>{
      const pick=examples?.get(id)
      return pick?.option===option&&!pick.previous&&individual.get(id)===option
    }))
    // Empty is significant for older drafts with no trustworthy click or batch marker.
    if(confirmed.length||restored)selection.manual_ids=confirmed
    if(selected&&affected.length)selection.position_pick={strategy:selected.id,ids:affected}
    if(fragments.active)selection.fragment_picks=fragments.picks
    if(active.length)selection.batches=active
    const applied=[...learned].filter(available)
    if(applied.length)selection.learned_ids=applied
    return {affected,choices,manual,count:auto.filter(available).length+manual,selection}
  }
  return { available, matching, excludedIds, resolvePosition }
}

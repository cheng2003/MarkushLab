import { needsAttention } from './reviewRows.js'

export const isEvent = filter => filter === 'excluded' || filter === 'undo'

export function reviewKeys(actor, root, batchId) {
  return {
    prefs: JSON.stringify(['review',actor,root,batchId]),
    trace: JSON.stringify(['writing',actor,root,batchId]) + '.trace',
  }
}

function restoredValue(prior, variables, same) {
  const column = variables.find(c => c.group === prior.group && c.slot === prior.slot)
  if (same) return column?.values.some(v=>String(v.id)===prior.valueFilter) ? prior.valueFilter : ''
  if (!prior.term) return ''
  const found = column?.values.filter(v => v.term === prior.term)
  return found?.length === 1 ? String(found[0].id) : ''
}

function restoredChoice({ trace, line, revision, data }, prior, same, read) {
  try {
    const target = JSON.parse(read(trace))
    if (target && target.line === line && target.from === revision) return target
    const row = data.rows.find(r => r.line === line)
    const match = data.variables.find(c => c.group === prior.group && c.slot === prior.slot &&
      (same || row?.cells[c.key] || row?.candidate_groups.includes(c.group)))
    return match && prior.line === line ? {key:match.key, id:same ? prior.value : null} : null
  } catch { return null }
}

// IDs are local to a digest. A different version can reuse a unique term,
// never its old numeric ID. A live writing trace takes precedence over both.
export function restoreFilters(context, read = key => sessionStorage.getItem(key)) {
  const { prefs, data } = context
  let prior
  try { prior = JSON.parse(read(prefs)) || {} } catch { prior = {} }
  const same = prior.digest === data.digest
  const choice = restoredChoice(context, prior, same, read)
  const target = data.variables.find(c=>c.key===choice?.key)
  const validFilter = isEvent(prior.filter)
    ? data.exceptions?.some(e => e.disposition === prior.filter)
    : data.counts[prior.filter]
  return {
    prior,
    mode: prior.mode === 'issues' && !data.rows.some(needsAttention) ? 'matrix' : prior.mode || 'matrix',
    filter: validFilter ? prior.filter : '',
    valueFilter: target && !choice?.from ? restoredValue(prior, [target], same) : '',
    choice,
  }
}

// Changes describe the saved drawing, not a new assessment of a row. Only
// attribute an ID-only delta to a unique, applied input in this version.
export function reviewFocus(rows, summary, events = []) {
  const ids = new Map()
  for (const { id } of rows) ids.set(id, (ids.get(id) || 0) + 1)
  const applied = new Map((summary?.rows || [])
    .filter(r => ['automatic', 'selected'].includes(r.status)).map(r => [r.line, r.id]))
  const ownership = new Set(summary?.ownership_changes?.map(r => r.id))
  const cuts = new Set(summary?.cut_changes?.map(r => r.id))
  const records = new Map(rows.map(r => [r.line, r.id]))
  const exceptions = new Map()
  for (const e of events) {
    if (!isEvent(e.disposition) || records.get(e.line) !== e.id) continue
    if (!exceptions.has(e.line)) exceptions.set(e.line, new Set())
    exceptions.get(e.line).add(e.disposition === 'undo' ? '有撤回记录' : '有排除记录')
  }
  const lines = new Set()
  const changes = new Map()
  for (const row of rows) {
    const { line, id } = row
    const reasons = [...(exceptions.get(line) || [])]
    if (id && ids.get(id) === 1 && applied.get(line) === id) {
      if (ownership.has(id)) reasons.push('归属变化')
      if (cuts.has(id)) reasons.push('与常规切口不同')
    }
    if (reasons.length) changes.set(line, reasons.join(' · '))
    if (needsAttention(row) || reasons.length) lines.add(line)
  }
  return { lines, changes, enabled: rows.length >= 32 && lines.size > 0 && lines.size <= rows.length / 2 }
}

export function visibleRows({rows, mode, keyword, filter, column, valueFilter, events, priority}) {
  if (filter === 'priority') return rows.filter(r => priority.lines.has(r.line))
  return rows.filter(r => (
    (mode !== 'issues' || needsAttention(r) || isEvent(filter)) &&
    (!filter || (isEvent(filter) ? events.some(e => e.line === r.line && e.disposition === filter) : r.status === filter)) &&
    (!keyword.trim() || r.id === keyword.trim()) &&
    (!valueFilter || r.cells[column?.key]?.some(c => String(c.id) === valueFilter))
  ))
}

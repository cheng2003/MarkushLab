// Estimates are only a shortcut into the existing single-molecule review.
// Reject a stale or malformed estimate without removing the manual workflow.
export function currentQuestion(report, families, active) {
  const q = report?.question
  if (!q || !active.has(q.id) || typeof q.reason !== 'string') return null
  const family = families.find((f) => f.key === q.family && f.ids.includes(q.id))
  if (!family || !Array.isArray(q.choices) || !Array.isArray(q.affected)) return null
  const options = new Set(family.options.map((o) => o.key))
  if (options.size < 2 || q.choices.length !== options.size) return null

  const affected = new Set()
  for (const choice of q.choices) {
    if (!options.delete(choice?.option) || !Array.isArray(choice.ids)) return null
    if (choice.count !== choice.ids.length || new Set(choice.ids).size !== choice.count) return null
    for (const id of choice.ids) {
      if (id === q.id || !active.has(id)) return null
      affected.add(id)
    }
  }
  if (
    !affected.size ||
    affected.size !== q.affected.length ||
    !q.affected.every((id) => affected.delete(id))
  ) {
    return null
  }
  const counts = q.choices.map((c) => c.count)
  return q.low === Math.min(...counts) && q.high === Math.max(...counts) ? q : null
}

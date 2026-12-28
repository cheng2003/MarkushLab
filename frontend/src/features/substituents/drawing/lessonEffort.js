// Only in this preview. No telemetry, draft state or identifiers in storage.
export function keepLessonCredit(attempt, learned) {
  if (!attempt?.applied) return attempt
  const credit = attempt.credit.filter((id) => learned.has(id))
  return credit.length === attempt.credit.length ? attempt : { ...attempt, credit }
}

export function lessonProgress({ report, applied, credit }, current) {
  const attributed = new Set(credit)
  const learned = new Set(current.learned_ids)
  const options = new Map()
  for (const pick of current.selections || []) {
    for (const id of pick.ids) options.set(id, pick)
  }
  const retained = new Set()
  for (const pick of (applied && report.picks) || []) {
    for (const id of pick.ids) {
      const now = options.get(id)
      if (attributed.has(id) && learned.has(id) && now?.family === pick.family && now?.option === pick.option)
        retained.add(id)
    }
  }
  return {
    turns: report.analysis?.turns || 0,
    replies: report.analysis?.replies || 0,
    review: report.analysis?.review?.rows.length || 0,
    ready: report.ids?.length || 0,
    accepted: applied ? report.ids.length : 0,
    retained: retained.size,
  }
}

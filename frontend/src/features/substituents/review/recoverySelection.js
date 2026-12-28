/**
 * Select only unambiguous rows and retain the user's explicit choice of one
 * drawing for a repeated row. Filtering never resolves a hidden conflict.
 * @typedef {{line: number, token: string, disposition?: string, multipleTargets?: boolean}} RecoveryEvent
 * @param {RecoveryEvent[]} events
 * @param {RecoveryEvent[]} listed
 * @param {Set<string>} picked
 */
export function recoverySelection(events, listed, picked) {
  /** @type {Map<number, string[]>} */
  const byLine = new Map()
  for (const event of events) {
    const options = byLine.get(event.line) ?? []
    options.push(event.token)
    byLine.set(event.line, options)
  }
  const conflicts = new Set()
  const tokens = new Set()
  const visible = new Set(listed.map((e) => e.token))
  for (const { line, token, multipleTargets } of listed) {
    const options = byLine.get(line) ?? []
    if (options.length === 1 && !multipleTargets) tokens.add(token)
    else if (!conflicts.has(line)) {
      conflicts.add(line)
      const selected = options.filter((id) => picked.has(id))
      if (selected.length === 1 && visible.has(selected[0])) tokens.add(selected[0])
    }
  }
  return { conflicts: conflicts.size, tokens }
}

/**
 * Record conflicts before applying the outer status filter. A deliberate
 * click on one named drawing bypasses this bulk entry point.
 * @param {RecoveryEvent[]} events
 * @param {string | null} disposition
 * @param {Set<number>} lines
 * @returns {RecoveryEvent[]}
 */
export function recoveryScope(events, disposition, lines) {
  const seen = new Set()
  const conflicts = new Set()
  for (const event of events) {
    if (seen.has(event.line)) conflicts.add(event.line)
    seen.add(event.line)
  }
  return events
    .filter((e) => !disposition || (disposition === e.disposition && lines.has(e.line)))
    .map((e) => (conflicts.has(e.line) ? { ...e, multipleTargets: true } : e))
}

/** @param {RecoveryEvent[]} events */
export function initialRecoverySelection(events) {
  return new Set(events.length === 1 && !events[0].multipleTargets ? [events[0].token] : [])
}

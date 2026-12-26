import { withheld } from './drawingStatus.js'
import { replayable, resolveFragments } from './previewTasks.js'

/** @import * as Drawing from './drawingTypes.js' */

/**
 * @typedef {object} Trial
 * @property {{ excluded_ids: string[], undoable_ids?: string[], previous_batch_ids?: string[] }} result
 * @property {{ selections?: Drawing.DrawingChoice[] }} [report]
 * @property {Drawing.DecisionDraft | null} [restored]
 */

/**
 * Keep the server's initial choice set distinct from the last saved examples.
 * Reference equality is used to tell an untouched trial from a manual reset.
 *
 * @param {{trial: Trial, taught: Drawing.Choices}} input
 * @returns {Drawing.DecisionState}
 */
export function initialDecisions({ trial, taught }) {
  const { result, restored } = trial
  const initial = new Map(taught)
  for (const pick of trial.report?.selections || []) {
    for (const id of pick.ids) initial.set(id, pick.option)
  }
  /** @type {Map<string, Drawing.Example>} */
  const examples = new Map()
  if (!restored) {
    for (const id of result.undoable_ids || []) {
      const option = taught.get(id)
      if (option !== undefined && !result.previous_batch_ids?.includes(id)) {
        examples.set(id, { option, previous: true })
      }
    }
  }
  return {
    initial,
    examples,
    individual: restored ? new Map(restored.individual) : initial,
    position: restored?.position || '',
    batches: restored?.batches || [],
    redo: [],
    learned: new Set(restored?.learned_ids),
    excluded: new Set(restored?.excluded_ids || result.excluded_ids),
    undo: new Set(restored?.undo_ids),
    lock: false,
    fragments: { picks: restored?.fragment_picks || [], redo: restored?.fragment_redo || [] },
  }
}

/**
 * Restore exactly the choices, including explicit deferrals and fragment redo.
 * Locks, examples, authorization and preview tickets are never draft fields.
 *
 * @param {Drawing.DecisionState} state
 * @param {string | null} expectedHead
 * @param {string} jobId
 * @param {string} instruction
 * @returns {Drawing.DecisionDraft}
 */
export function decisionDraft(state, expectedHead, jobId, instruction) {
  const { individual, position, excluded, undo, batches, learned, fragments } = state
  return {
    expected_head: expectedHead,
    job_id: jobId,
    instruction,
    individual: [...individual],
    position,
    excluded_ids: [...excluded],
    undo_ids: [...undo],
    ...(batches.length ? { batches } : {}),
    ...(learned.size ? { learned_ids: [...learned] } : {}),
    ...(fragments.picks.length ? { fragment_picks: fragments.picks } : {}),
    ...(fragments.redo.length ? { fragment_redo: fragments.redo } : {}),
  }
}

/**
 * Validate the entire proposal before applying any part. Keep a position switchable
 * only if its current scope matches the server's proposal exactly.
 *
 * @param {{picks: Drawing.DrawingChoice[], choice?: string}} proposal
 * @param {{
 *   positions: Drawing.Plan[], families: Drawing.Family[],
 *   matching: (plan: Drawing.Plan) => string[], untouched: (id: string) => boolean
 * }} context
 * @param {string[]} [lessonIds]
 * @returns {Drawing.Suggestion | null}
 */
export function comparisonAction({ picks, choice }, { positions, families, matching, untouched }, lessonIds) {
  /** @type {Drawing.Choices} */
  const proposed = new Map()
  for (const pick of picks) {
    const family = families.find((item) => item.key === pick.family)
    const option = family?.options.find((item) => item.key === pick.option)
    if (!family || !option || !pick.ids.length) return null
    for (const id of pick.ids) {
      if (!family.ids.includes(id) || !Object.hasOwn(option.assignments, id) || proposed.has(id)) return null
      proposed.set(id, pick.option)
    }
  }
  const shared = positions.find((item) => item.id === choice)
  const scope = shared ? matching(shared) : []
  const entries = [...proposed].filter(([id]) => untouched(id))
  if (
    shared &&
    scope.length === proposed.size &&
    scope.every((id) => proposed.get(id) === shared.options_by_id[id])
  ) {
    return { type: 'position', value: shared.id, ids: entries.map(([id]) => id), lessonIds }
  }
  return { type: 'comparison', entries, lessonIds }
}

/**
 * @param {Drawing.Batch[]} redo
 * @param {ReadonlyMap<string, Drawing.Plan>} plans
 * @param {(id: string) => boolean} untouched
 */
export function retryBatches(redo, plans, untouched) {
  return redo
    .map((batch) => ({
      ...batch,
      ids: batch.ids.filter(
        (id) => untouched(id) && Object.hasOwn(plans.get(batch.strategy)?.options_by_id || {}, id),
      ),
    }))
    .filter((batch) => batch.ids.length)
}

/**
 * @param {ReadonlySet<string>} values
 * @param {string} id
 */
function toggle(values, id) {
  const next = new Set(values)
  if (!next.delete(id)) next.add(id)
  return next
}

/**
 * @param {Drawing.DecisionState['fragments']} fragments
 * @param {string[]} ids
 */
function detach(fragments, ids, redoOnly = false) {
  if (!fragments.redo.length && (redoOnly || !fragments.picks.length)) return fragments
  const removed = new Set(ids)
  /** @param {Drawing.FragmentPick[]} picks */
  const without = (picks) =>
    picks
      .map((pick) => ({
        ...pick,
        ids: pick.ids.filter((id) => !removed.has(id)),
      }))
      .filter((pick) => pick.ids.length)
  return { picks: redoOnly ? fragments.picks : without(fragments.picks), redo: without(fragments.redo) }
}

/**
 * @param {Drawing.DecisionState} state
 * @param {Extract<Drawing.DrawingAction, {type: 'choose'}>} action
 */
function choose(state, { ids, option }) {
  const learned = new Set(state.learned)
  const individual = new Map(state.individual)
  const examples = new Map(state.examples)
  for (const id of ids) {
    if (withheld(id, state.undo, state.excluded)) continue
    learned.delete(id)
    // An explicit deferral blocks future shared actions just like a manual choice.
    individual.set(id, option || '')
    if (option) examples.set(id, { option })
    else examples.delete(id)
  }
  return { ...state, individual, learned, examples, fragments: detach(state.fragments, ids) }
}

/**
 * @param {Drawing.DecisionState} state
 * @param {Drawing.Suggestion} action
 */
function applySuggestion(state, action) {
  const learned = action.lessonIds ? new Set([...state.learned, ...action.lessonIds]) : state.learned
  if (action.type === 'position') {
    return { ...state, learned, position: action.value, fragments: detach(state.fragments, action.ids, true) }
  }
  const individual = new Map(state.individual)
  const examples = new Map(state.examples)
  for (const [id, option] of action.entries) {
    individual.set(id, option)
    examples.delete(id)
  }
  const ids = action.entries.map(([id]) => id)
  return { ...state, learned, individual, examples, fragments: detach(state.fragments, ids, true) }
}

/**
 * @param {Drawing.DecisionState} state
 * @param {Drawing.DrawingAction} action
 * @returns {Drawing.DecisionState}
 */
export function drawingReducer(state, action) {
  const { batches, fragments } = state
  const { picks, redo } = fragments
  const { type } = action
  switch (type) {
    case 'choose':
      return choose(state, action)
    case 'exclude':
      return {
        ...state,
        excluded: toggle(state.excluded, action.id),
        fragments: detach(fragments, [action.id]),
      }
    case 'withdraw':
      return { ...state, undo: toggle(state.undo, action.id), fragments: detach(fragments, [action.id]) }
    case 'lock':
      return { ...state, lock: action.checked }
    case 'resetIndividual':
      return { ...state, individual: action.taught, examples: new Map(), learned: new Set() }
    case 'releaseHeld': {
      const individual = new Map(state.individual)
      for (const id of action.ids) {
        const option = action.taught.get(id)
        if (option !== undefined) individual.set(id, option)
        else individual.delete(id)
      }
      return { ...state, individual }
    }
    case 'position':
    case 'comparison':
      return applySuggestion(state, action)
    case 'undoLesson': {
      const individual = new Map(state.individual)
      for (const id of state.learned) individual.delete(id)
      return { ...state, individual, learned: new Set() }
    }
    case 'batch':
      return {
        ...state,
        batches: [...batches, action.batch],
        redo: action.redo || [],
        fragments: detach(fragments, action.batch.ids, true),
      }
    case 'undoBatch':
      if (!batches.length) return state
      return { ...state, batches: batches.slice(0, -1), redo: [batches[batches.length - 1], ...state.redo] }
    case 'applyFragment': {
      const next = [...picks, action.pick]
      if (!resolveFragments(action.book, next)) return state
      // While a position is active, unrelated redo rows keep its scope from
      // growing. A scratch cannot contain two cuts for the same fragment.
      const remaining = state.position
        ? detach(fragments, action.pick.ids, true).redo.filter(
            (pick) => pick.fragment !== action.pick.fragment,
          )
        : []
      return { ...state, fragments: { picks: next, redo: remaining } }
    }
    case 'reviseFragment':
    case 'undoFragment': {
      const pick = action.type === 'undoFragment' ? picks.at(-1) : action.pick
      if (!pick || !picks.includes(pick)) return state
      return {
        ...state,
        fragments: { picks: picks.filter((entry) => entry !== pick), redo: [...redo, pick] },
      }
    }
    case 'replayFragment': {
      const pick = replayable(action.book, picks, redo.at(-1), action.held)
      if (!pick) return state
      return { ...state, fragments: { picks: [...picks, pick], redo: redo.slice(0, -1) } }
    }
    case 'resetFragments':
      return { ...state, fragments: { picks: [], redo: [] } }
    default:
      throw new Error('Unknown drawing action: ' + /** @satisfies {never} */ (type))
  }
}

/** @import * as Drawing from './drawingTypes.js' */
/**
 * @typedef {{basis:string,sites:string[],groups:string[][]}} ProjectRule
 * @typedef {Omit<Drawing.PreviewSelection,'instruction'|'lock'> & {expected_head:string|null,job_id:string,held_ids:string[]}} Base
 * @typedef {{result: {cut_ids?:string[],reviewed_cut_ids?:string[],protected_ids?:string[],undoable_ids?:string[],excluded_ids?:string[]}, restored?: Drawing.DecisionDraft|null,report?:{lesson_ai?:boolean,preview_grant?:string}}} Trial
 * @typedef {{ids:string[],picks:Drawing.DrawingChoice[],examples:string[],conditions:Record<string,string[]>,used_model:boolean,after:number,remaining:number,scope_complete:boolean,extra_count:number,project_rule?:ProjectRule,rule_description?:string,ownership_changes?:string[],reasons?:Record<string,string[]>}} Plan
 * @typedef {Partial<Plan> & {warning?:string, analysis?: {summary?:string,question?:{instruction:string,count:number}}}} Report
 * @typedef {{message:string,plan?:Plan}} Suggestion
 */

/** @param {string} actor @param {string} root */
export function projectKey(actor, root) {
  if (typeof actor !== 'string' || !actor.trim() || !/^\/projects\/[\w-]+$/.test(root)) return null
  return JSON.stringify(['markush.projectPreference.v1', actor, root])
}

/** @param {string|null} raw @returns {ProjectRule|null} */
export function parseRule(raw) {
  if (!raw || raw.length > 105000) return null
  try {
    const rule = JSON.parse(raw)
    const digest = /^[a-f0-9]{64}$/
    if (
      Object.keys(rule).sort().join('/') !== 'basis/groups/sites' ||
      typeof rule.basis !== 'string' ||
      !digest.test(rule.basis)
    )
      return null
    const { sites, groups } = rule
    if (
      !Array.isArray(sites) ||
      sites.length > 6 ||
      sites.some((s) => typeof s !== 'string' || !/^R[1-9][0-9]{0,8}$/.test(s))
    )
      return null
    if (
      !Array.isArray(groups) ||
      !groups.length ||
      groups.length > 12 ||
      groups.some(
        (g) =>
          !Array.isArray(g) ||
          (sites.length ? g.length !== 1 : g.length < 2) ||
          g.length > 128 ||
          g.some((h) => typeof h !== 'string' || !digest.test(h)),
      )
    )
      return null
    return rule
  } catch {
    return null
  }
}

/**
 * A single click on a family is not a set of independent demonstrations.
 * The caller passes only individual actions. Check the current payload too.
 * @param {Trial} trial @param {Base} base @param {[string,string][]} manual
 */
export function coachExamples({ result, restored }, base, manual) {
  const eligible = new Set([...(result.cut_ids || []), ...(result.reviewed_cut_ids || [])])
  const current = new Map(
    base.selections.flatMap((p) => p.ids.map((id) => /** @type {const} */ ([id, p.option]))),
  )
  for (const id of [
    ...(result.undoable_ids || []),
    ...(result.excluded_ids || []),
    ...(result.protected_ids || []),
    ...(restored?.manual_ids || []),
    ...(restored?.suspended_manual_ids || []),
    ...base.held_ids,
    ...(base.excluded_ids || []),
    ...(base.undo_ids || []),
    ...(base.learned_ids || []),
    ...(base.position_pick?.ids || []),
    ...(base.batches || []).flatMap((p) => p.ids),
    ...(base.fragment_picks || []).flatMap((p) => p.ids),
  ])
    eligible.delete(id)
  const clicked = new Map(manual)
  return [...new Set(base.manual_ids)].filter(
    (id) => eligible.has(id) && clicked.has(id) && current.get(id) === clicked.get(id),
  )
}

/**
 * Reject a stale or malformed reply as a unit. The final apply handler also
 * checks the family and option against the live whole-row menus.
 * @param {Report} report @param {string[]} examples @param {Set<string>} targets
 * @returns {report is Plan}
 */
function verified(report, examples, targets) {
  const { ids, picks } = report
  if (
    report.warning ||
    report.used_model !== false ||
    !Array.isArray(ids) ||
    !ids.length ||
    !Array.isArray(picks) ||
    !Array.isArray(report.examples) ||
    report.examples.length !== examples.length ||
    !examples.every((id) => report.examples?.includes(id)) ||
    typeof report.scope_complete !== 'boolean' ||
    !Number.isInteger(report.extra_count) ||
    !Number.isInteger(report.after) ||
    !Number.isInteger(report.remaining) ||
    new Set(ids).size !== ids.length ||
    !ids.every((id) => targets.has(id))
  )
    return false
  const remaining = new Set(ids)
  return (
    picks.every(
      (p) =>
        typeof p.family === 'string' &&
        typeof p.option === 'string' &&
        Array.isArray(p.ids) &&
        p.ids.length > 0 &&
        p.ids.every((id) => remaining.delete(id)),
    ) && !remaining.size
  )
}

/**
 * All proposals come from the local endpoint. The optional intermediate
 * model request only ranks the server's pre-measured candidate summaries.
 * @param {{base:Base,examples:string[],targets:Set<string>,saved:ProjectRule|null,allowAI:boolean,signal:AbortSignal,send:(body:Record<string, unknown>)=>Promise<Report>}} options
 * @returns {Promise<Suggestion>}
 */
export async function proposePreference({ base, examples, targets, saved, allowAI, signal, send }) {
  const local = {
    ...base,
    example_ids: examples,
    instruction: '',
    use_model: false,
    consent: false,
    coach: true,
  }
  /** @param {Record<string, unknown>} body */
  async function request(body) {
    signal.throwIfAborted()
    const report = await send(body)
    signal.throwIfAborted()
    return report
  }
  if (!saved && examples.length < 2) return { message: '还需单独调整至少两条。' }
  const first = await request(saved ? { ...local, project_rule: saved } : local)
  /** @param {Plan} plan */
  function unsafe(plan) {
    if (!plan.scope_complete) return '组合范围未核完，保留手选，请按原候选逐条核对。'
    if (plan.ownership_changes?.length) return '建议会改变原归属，保留手选，请逐条核对。'
    return ''
  }
  if (verified(first, examples, targets)) {
    if (unsafe(first)) return { message: unsafe(first) }
    return { message: saved ? '已在本机复核本项目的拆分偏好。' : '已在本机找到共同切口。', plan: first }
  }
  const reason = first.warning || '没有符合条件的唯一拆分方式。'
  // The legacy endpoint has no separate warning codes. Only the two explicit
  // ambiguity notices or a completed, empty match may invite a comparison.
  // Unknown failures and unfinished checks stay local.
  const ambiguous =
    first.warning === '示范切口的化学环境不一致或重复出现，请分开示范或单独按文字要求分析。' ||
    first.warning?.startsWith('规则与示范不符或无法唯一解释示范，请核对 ')
  const empty =
    first.used_model === false &&
    !first.warning &&
    Array.isArray(first.ids) &&
    !first.ids.length &&
    !Object.keys(first.reasons || {}).some((reason) => reason.includes('超时'))
  if (saved || allowAI !== true || first.ids?.length || first.picks?.length || (!ambiguous && !empty))
    return { message: reason }
  const answer = await request({
    ...base,
    example_ids: examples,
    instruction: '归纳示范',
    consent: false,
    use_model: true,
    refine: true,
  })
  const question = answer.analysis?.question
  if (!question?.instruction || !Number.isInteger(question.count) || question.count < 1) {
    return { message: answer.warning || answer.analysis?.summary || reason }
  }
  const checked = await request({ ...local, instruction: question.instruction })
  if (!verified(checked, examples, targets)) {
    return { message: checked.warning || 'AI 建议未通过本机复核，请继续逐条核对。' }
  }
  if (unsafe(checked)) return { message: unsafe(checked) }
  if (checked.ids.length !== question.count) return { message: 'AI 推荐条数与本机复核不符，请逐条核对。' }
  return { message: 'AI 推荐的规则已在本机复核。', plan: checked }
}

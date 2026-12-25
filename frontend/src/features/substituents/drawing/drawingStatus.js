// Provenance, row destination and gallery progress are separate dimensions.
// A row can be automatic and protected, or manually chosen but still pending review.
export const originLabels = Object.freeze({
  fragment: '片段批选',
  position: '位置批选',
  batch: '整批切法',
  learned: '按规则填入',
  previous: '原式沿用',
  manual: '本轮手选',
  restored: '暂存恢复，来源待核',
  unverified: '来源待核',
})

export const rowLabels = Object.freeze({
  invalid: '导入异常',
  undo: '撤回示例',
  excluded: '本图排除',
  held: '暂不采用',
  linked: '需联选',
  pending: '待选拆分',
  selected: '已选择',
  automatic: '自动匹配',
  protected: '受保护',
  review: '待核对',
  limited: '搜索未完成',
  failed: '计算失败',
  blocked: '通式待检查',
  unmatched: '暂未匹配',
  unknown: '原因待核对',
})

export const fragmentLabels = Object.freeze({
  chosen: '已选',
  pending: '待选择',
  review: '待核对',
  not_applicable: '不适用',
  protected: '已锁定',
  automatic: '自动确定',
  done: '已处理',
})

/**
 * @param {string} reason
 * @returns {'limited' | 'failed' | 'blocked' | 'unmatched' | 'unknown'}
 */
export function pendingCode(reason) {
  if (['timeout', 'search_limited', 'mapping_limit', 'alignment_limit'].includes(reason)) return 'limited'
  if (reason === 'calculation_failed') return 'failed'
  if (reason === 'drawing_blocked') return 'blocked'
  if (['template_mismatch', 'chemical_exclusion'].includes(reason)) return 'unmatched'
  return 'unknown'
}

/**
 * Withdrawing a previous example temporarily supersedes exclusion. Cancelling
 * the withdrawal must reveal the earlier exclusion, not change that decision.
 *
 * @param {string} id
 * @param {ReadonlySet<string>} undo
 * @param {ReadonlySet<string>} excluded
 * @returns {'undo' | 'excluded' | ''}
 */
export function withheld(id, undo, excluded) {
  if (undo.has(id)) return 'undo'
  if (excluded.has(id)) return 'excluded'
  return ''
}

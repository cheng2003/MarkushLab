/** @param {import('./drawingTypes').DraftChoices} draft */
export function choiceSummary(draft) {
  const undo = new Set(draft.undo_ids)
  const excluded = new Set(draft.excluded_ids.filter((id) => !undo.has(id)))
  const active = draft.individual.filter(([id]) => !excluded.has(id) && !undo.has(id))
  const count = active.filter(([, value]) => value).length
  const overrides = new Set(active.map(([id]) => id))
  const batch = new Set(
    (draft.batches || [])
      .flatMap((b) => b.ids)
      .filter((id) => !excluded.has(id) && !undo.has(id) && !overrides.has(id)),
  )
  return [
    '逐条选择 ' + count + ' 条',
    '排除 ' + excluded.size + ' 条',
    undo.size ? '撤回 ' + undo.size + ' 条' : null,
    batch.size ? '整批选择 ' + batch.size + ' 条' : null,
    draft.fragment_picks?.length ? '片段选择 ' + draft.fragment_picks.length + ' 种' : null,
    draft.fragment_redo?.length ? '重做记录 ' + draft.fragment_redo.length + ' 种' : null,
    active.length > count ? '暂不采用 ' + (active.length - count) + ' 条' : null,
    draft.position ? '另有跨类位置选择' : null,
  ]
    .filter(Boolean)
    .join('，')
}

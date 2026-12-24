import { useState } from 'react'

// A preview with conflicts becomes eligible for saving only after confirmation.
// The editor invalidates it on canvas, mode or display changes.
export function useFragmentSplit(splitConfig, displayMode, checkCanvas) {
  const [nameReview, setNameReview] = useState(null)
  const [splitPreview, setSplitPreview] = useState(null)

  async function checkSplit(structure, version, { apply = false } = {}) {
    const accepted = apply && splitPreview
    const preview = accepted || await splitConfig.onPreviewSplit(structure, displayMode)
    checkCanvas(version)
    if (!accepted && preview.name_conflicts?.length) {
      setNameReview({
        code: 'split_name_conflict',
        message: '以下名称已在当前通式中使用。',
        conflicts: preview.name_conflicts,
        preview,
      })
      return false
    }
    if (!apply) {
      setSplitPreview(preview)
      return false
    }
    const names = Object.fromEntries((preview.name_conflicts || []).map(c => [c.name, c.suggestion]))
    await splitConfig.onApplySplit(structure, displayMode, () => checkCanvas(version), names)
    return true
  }

  function resolveNames(switchMode, previewSplit) {
    setNameReview(null)
    if (nameReview.code === 'fragment_name_conflict') switchMode('split')
    else if (nameReview.preview) setSplitPreview(nameReview.preview)
    else previewSplit()
  }

  return { nameReview, setNameReview, splitPreview, setSplitPreview, checkSplit, resolveNames }
}

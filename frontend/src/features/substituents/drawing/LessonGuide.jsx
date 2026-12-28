import React, { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { previewRequest } from '../../../services/aiPreview'
import { captureWorkspaceSession } from '../../../services/api'
import { currentQuestion } from './drawingGuide'

// Keyed by the same snapshot as /learn. An estimate never takes the dialog's
// busy state, confirms a choice, or requests permission to use a model.
export default function LessonGuide({ path, token, families, active, anchor, onReview }) {
  const [report, setReport] = useState(null)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const sameSession = captureWorkspaceSession()
    const timer = window.setTimeout(async () => {
      if (!sameSession()) return
      const body = { ...JSON.parse(token), use_model: false, consent: false }
      try {
        const result = await previewRequest(path + '/guide', body, signal, () => {})
        if (!signal.aborted && sameSession()) setReport(result)
      } catch {
        // This shortcut is optional. Manual review and /learn remain available.
      }
    }, 400)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [path, token])

  const q = currentQuestion(report, families, active)
  if (!q) {
    const hint = report?.length_question
    if (!hint || report.partial || !active.has(hint.first)) return null
    return (
      <p>
        这些位置都只留一个重原子吗？如果符合你的要求，可在上方输入
        <code>{hint.instruction}</code> 后点“本机核对”。预计可核对 {hint.count} 条，先看 {hint.first}
        。还需核对切口与范围。
      </p>
    )
  }
  const range = q.low === q.high ? q.high : q.low + '–' + q.high
  const options = families.find((f) => f.key === q.family).options
  const estimate = (
    <>
      本机初估可帮助判断另外 {range} 条，仍需核验
      {report.partial && (
        <>
          （仅比较 {report.checked} / {report.remaining} 条）
        </>
      )}
    </>
  )
  const link = (
    <>
      <button type="button" className="text-button" onClick={() => onReview(q.id)}>
        先核对 {q.id}
      </button>
      {' · '}
      {estimate}
    </>
  )
  return (
    <>
      {anchor.current ? createPortal(link, anchor.current) : link}
      <details>
        <summary>为什么建议先看 {q.id}</summary>
        <p>
          {q.reason} {q.menu_count > 0 && <>单个回答最多涉及 {q.menu_count} 种候选特征。</>}{' '}
          可先手选或暂缓，勾选后才作为示范。
        </p>
        {options.map(({ key }, i) => {
          const { count, ids } = q.choices.find((c) => c.option === key)
          return (
            <p key={key}>
              拆分方式 {i + 1} · 预计影响 {count} 条 {ids.join('、')}
            </p>
          )
        })}
      </details>
    </>
  )
}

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
  if (!q) return null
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
        <p>{q.reason} 可先手选或暂缓，勾选后才作为示范。</p>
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

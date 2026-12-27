import React from 'react'

export default function DraftFindings({ report, expanded = false }) {
  if (!report?.count) return null
  return (
    <details className="drawing-review" aria-label="系统原稿图文核对" open={expanded}>
      <summary>系统原稿图文核对 · {report.count} 处待核对</summary>
      {report.findings.map((warning, index) => (
        <p key={index}>
          权利要求 {warning.claim} · {warning.formula} · {warning.site} · {warning.message}
          {warning.ids.length > 0 && (
            <>
              {' '}
              对应编号 {warning.ids.join('、')}
              {warning.total > warning.ids.length && ` 等 ${warning.total} 条`}。
            </>
          )}
        </p>
      ))}
      {report.count > report.findings.length && <p>只列前 {report.findings.length} 处。</p>}
      <p>以上提示只核对本版系统原稿，人工文字仍需另行核对。</p>
    </details>
  )
}

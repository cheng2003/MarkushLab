import React, { useEffect, useRef, useState } from 'react'
import { downloadWordFile } from '../services/wordDownload'

// Keep the API link for accessibility and diagnostics. Download through fetch so
// the server can check the account displayed by this tab before it audits export.
export default function WordLink({ href, className, children }) {
  const request = useRef(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    setBusy(false)
    setError('')
    return () => {
      request.current?.abort()
      request.current = null
    }
  }, [href])

  async function download(event) {
    if (event.type === 'auxclick' && event.button !== 1) return
    event.preventDefault()
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      await downloadWordFile(href, { signal: controller.signal, failure: 'Word 导出失败，请稍后重试。' })
    } catch (e) {
      if (!controller.signal.aborted) setError(e.message)
    } finally {
      if (request.current === controller) {
        request.current = null
        setBusy(false)
      }
    }
  }
  return (
    <>
      <a
        href={href}
        className={className}
        aria-disabled={busy || undefined}
        onClick={download}
        onAuxClick={download}
        onContextMenu={(e) => e.preventDefault()}
        draggable={false}
      >
        {busy ? '正在导出…' : children}
      </a>
      {error && (
        <span className="field-error" role="alert">
          {error}
        </span>
      )}
    </>
  )
}

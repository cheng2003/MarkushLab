import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Send } from 'lucide-react'
import { api, dateTime } from '../../services/api'
import { Field, Modal } from '../../components/WorkbenchUi'

export default function FeedbackDialog({ page, admin, onClose }) {
  const [text, setText] = useState('')
  const [rows, setRows] = useState(null)
  const [loading, setLoading] = useState(admin)
  const [loadFailed, setLoadFailed] = useState(false)
  const [note, setNote] = useState(null)
  const [sending, setSending] = useState(false)
  const latestLoad = useRef(0)

  const load = useCallback(async () => {
    const request = ++latestLoad.current
    setLoading(true)
    setLoadFailed(false)
    try {
      const list = await api('/feedback')
      if (request === latestLoad.current) setRows(list)
    } catch {
      if (request === latestLoad.current) setLoadFailed(true)
    } finally {
      if (request === latestLoad.current) setLoading(false)
    }
  }, [])
  useEffect(() => {
    if (admin) load()
  }, [admin, load])

  async function submit(event) {
    event.preventDefault()
    if (!text.trim()) return
    setSending(true); setNote(null)
    try {
      await api('/feedback', { method: 'POST', body: { text: text.trim(), page } })
      setText('')
      setNote({ type: 'good', text: '已提交，管理员能看到。' })
      if (admin) load()
    } catch (error) {
      setNote({ type: 'error', text: error.message })
    } finally {
      setSending(false)
    }
  }

  return <Modal title="意见反馈" onClose={onClose}>
    <form className="dialog-form" onSubmit={submit}>
      <Field label="想让管理员知道什么？">
        <textarea value={text} onChange={event => setText(event.target.value)} rows={4} maxLength={2000}
          placeholder="例如：导入时报错、某一步不知道怎么操作、希望增加什么功能" autoFocus/>
      </Field>
      {note && <div className={'alert ' + note.type} role="status">{note.text}</div>}
      <div className="modal-footer">
        <span className="muted">{text.length}/2000</span>
        <button className="button primary" disabled={sending || !text.trim()}>
          {sending ? '正在提交…' : '提交'}<Send size={15}/></button>
      </div>
    </form>
    {admin && <section className="feedback-list">
      <h3>收到的反馈</h3>
      {loading && <p className="muted" role="status">正在读取…</p>}
      {loadFailed && <div className="alert error" role="alert">
        <span>暂时无法读取反馈。</span>
        <button type="button" className="button secondary small" onClick={load}>重试</button>
      </div>}
      {!loading && !loadFailed && rows?.length === 0 && <p className="muted">还没有反馈。</p>}
      {rows?.map(row => <article className="feedback-item" key={row.id}>
          <p>{row.text}</p>
          <small>{row.username} · {dateTime(row.created)}{row.page ? ' · ' + row.page : ''}</small>
        </article>)}
    </section>}
  </Modal>
}

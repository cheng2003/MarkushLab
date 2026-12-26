import React, { useEffect, useState } from 'react'
import { api } from '../../services/api'
import { Modal, Busy, Field } from '../../components/WorkbenchUi'

export default function ProjectMembers({ project, onClose, onLogout }) {
  const path = '/projects/' + project.id + '/members'
  const [members, setMembers] = useState(null)
  const [problem, setProblem] = useState('')
  const [saving, setSaving] = useState(false)
  const [attempt, retry] = useState(0)
  const [account, setAccount] = useState('')
  const [added, setAdded] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    api(path, { signal: controller.signal })
      .then((rows) => {
        if (!controller.signal.aborted) setMembers(rows)
      })
      .catch((e) => {
        if (!controller.signal.aborted) {
          if (e.status === 401) onLogout()
          else setProblem(e.message)
        }
      })
    return () => controller.abort()
  }, [path, attempt, onLogout])

  const username = account.trim()
  const existing = members?.some((m) => m.username === username)
  async function invite(event) {
    event.preventDefault()
    if (!members || saving || !username || existing) return
    setSaving(true)
    setProblem('')
    setAdded('')
    try {
      // Older servers require the role field. Management is determined by the server.
      await api(path, { method: 'PUT', body: { username, role: 'editor' } })
      setAdded(username)
      setAccount('')
      setMembers(null)
      retry((n) => n + 1)
    } catch (e) {
      if (e.status === 401) onLogout()
      else setProblem(e.message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal
      title="项目成员"
      pending={saving}
      onClose={() => {
        if (!saving) onClose()
      }}
    >
      <form className="dialog-form" onSubmit={invite}>
        <p>「{project.name}」的成员可以查看项目资料，在已开放的功能中共同写稿、恢复历史版本和确认当前稿。</p>
        <Field label="同事账号">
          <input required value={account} disabled={saving} onChange={(e) => setAccount(e.target.value)} />
        </Field>
        <div className="form-strip">
          <button
            type="submit"
            className="button primary small"
            disabled={saving || !members || !username || existing}
          >
            添加成员
          </button>
          {existing ? (
            <small>该账号已在项目中。</small>
          ) : (
            added && <small role="status">已添加 {added}。</small>
          )}
        </div>
        {problem && (
          <div role="alert" className="alert error">
            {problem}
            {!members && (
              <button
                type="button"
                className="text-button"
                onClick={() => {
                  setProblem('')
                  retry((n) => n + 1)
                }}
              >
                重读名单
              </button>
            )}
          </div>
        )}
        {members ? (
          <ul>
            {members.map((m) => (
              <li key={m.username}>
                <span>{m.username}</span> · {m.is_owner ? '负责人' : '协作成员'}
              </li>
            ))}
          </ul>
        ) : (
          !problem && <Busy>正在读取成员…</Busy>
        )}
      </form>
    </Modal>
  )
}

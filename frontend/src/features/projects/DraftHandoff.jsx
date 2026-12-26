import React, { useEffect, useState } from 'react'
import { api, dateTime } from '../../services/api'
import { readJob } from '../../services/workspaceRequests'
import { Busy, Modal } from '../../components/WorkbenchUi'

function CandidateGroups({ batch, candidates }) {
  const groups = candidates.flatMap((item) => item.groups)
  const assigned = new Set(groups.flatMap((group) => Object.keys(group.assignments)))
  const missing = batch.records.filter((row) => !assigned.has(row.id))
  const pending = candidates.flatMap((item) => item.pending || [])
  return (
    <>
      <p>
        本批 {batch.filename} · {batch.records.length} 条输入 · {groups.length} 组候选
      </p>
      <div className="stack">
        {groups.map((group, index) => (
          <div key={index}>
            <strong>{group.name}</strong> <code>{group.core}</code>
            <div>编号 {Object.keys(group.assignments).join('、')}</div>
          </div>
        ))}
      </div>
      <p>
        未分配 {missing.length} 条
        {missing.length ? ' · ' + missing.map((row) => row.id || '第 ' + row.line + ' 行').join('、') : ''}
        {pending.length > 0 && (
          <>
            。待核对 {pending.length} 条 ·{' '}
            {pending.map((row) => (typeof row === 'object' ? row.id || row.reason : row)).join('、')}
          </>
        )}
      </p>
    </>
  )
}

export default function DraftHandoff({ workspace }) {
  const {
    root,
    state: { batch, draft_pending: job },
    actorLabel,
    refresh,
    onLogout,
  } = workspace
  const [open, setOpen] = useState(false)
  const [detail, setDetail] = useState(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  useEffect(() => {
    if (!open || saved) return
    const ctl = new AbortController()
    readJob(root, job.id, 'scaffolds', batch.id, ctl.signal)
      .then((next) => {
        if (ctl.signal.aborted) return
        if (
          next.status !== 'done' ||
          next.draft_pending !== true ||
          next.draft_requested_by !== job.draft_requested_by ||
          !next.result?.candidates?.some((item) => item.groups.length)
        )
          throw new Error('候选已失效，请重新读取项目。')
        setDetail(next)
      })
      .catch((e) => {
        if (!ctl.signal.aborted) {
          if (e.status === 401) onLogout()
          else setError(e.message)
        }
      })
    return () => ctl.abort()
  }, [open, saved, root, job.id, job.draft_requested_by, batch.id, onLogout])

  async function adopt() {
    if (saving || !detail || saved || error) return
    setSaving(true)
    try {
      await api(root + '/batches/' + batch.id + '/design-runs/adopt', {
        method: 'POST',
        body: { job_id: detail.id, confirmed: true },
      })
      setSaved(true)
      setOpen(false)
      await refresh('check')
    } catch (e) {
      if (e.status === 401) onLogout()
      else setError(e.message)
    } finally {
      setSaving(false)
    }
  }

  if (saved)
    return (
      <div className="alert good" role="status">
        已创建基础稿。
        <button className="text-button" onClick={() => refresh('check')}>
          重新读取当前稿
        </button>
      </div>
    )
  return (
    <div className="alert warn">
      <span>{job.draft_reason} 可核对候选后接手。</span>
      <button
        className="button secondary small"
        onClick={() => {
          setDetail(null)
          setError('')
          setOpen(true)
        }}
      >
        核对并接手首稿
      </button>
      {open && (
        <Modal
          title="接手候选并创建基础稿"
          pending={saving && '正在创建…'}
          onClose={() => {
            if (!saving) setOpen(false)
          }}
        >
          <div className="dialog-form">
            {detail ? (
              <>
                <p>
                  发起记录显示「{detail.draft_requested_by}」，任务创建于 {dateTime(detail.created)}。
                  {detail.draft_reason}
                </p>
                <CandidateGroups batch={batch} candidates={detail.result.candidates} />
                <p>
                  接手后将采用以上全部分组，由{actorLabel}新建全组待确认基础稿并重新核算。不会沿用外发授权。
                </p>
              </>
            ) : (
              !error && <Busy>正在核对候选来源…</Busy>
            )}
            {error && (
              <div className="alert error" role="alert">
                {error}
              </div>
            )}
            <div className="modal-footer">
              <button className="button secondary" disabled={saving} onClick={() => setOpen(false)}>
                取消
              </button>
              <button className="button primary" disabled={!detail || !!error || saving} onClick={adopt}>
                确认接手并创建基础稿
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  )
}

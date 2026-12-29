import React, { useEffect, useState } from 'react'
import { api } from '../../services/api'
import { Modal, Busy } from '../../components/WorkbenchUi'

const modes = { off: '仅本机核对', batch: '仅限已批准的账号和批次', project: '本项目已开启' }

/**
 * @typedef {{ mode: 'off' | 'batch' | 'project', version: number, available: boolean }} Permission
 * @param {{ project: { id: string, name: string }, onClose: () => void, onLogout: () => void }} props
 */
export default function PreviewPermission({ project, onClose, onLogout }) {
  const path = '/projects/' + project.id + '/preview-permission'
  const [status, setStatus] = useState(/** @type {Permission | null} */ (null))
  const [problem, setProblem] = useState('')
  const [pending, setPending] = useState(false)
  const [attempt, retry] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const options = { method: 'GET', signal: controller.signal }
    api(path, options)
      .then((data) => {
        if (!controller.signal.aborted) setStatus(data)
      })
      .catch((e) => {
        if (controller.signal.aborted) return
        if (e.status === 401) onLogout()
        else setProblem(e.message)
      })
    return () => controller.abort()
  }, [path, attempt, onLogout])

  /** @param {boolean} allow */
  async function change(allow) {
    if (!status || pending) return
    setPending(true)
    try {
      const options = {
        method: 'PUT',
        body: { allow_anonymous: allow, expected_version: status.version },
      }
      const result = await api(path, options)
      setStatus(result)
    } catch (e) {
      if (e instanceof Error && 'status' in e && e.status === 401) onLogout()
      else {
        setStatus(null)
        setProblem(e instanceof Error ? e.message : '设置未保存，请重新读取。')
      }
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal title="自动预览" wide={false} pending={pending} onClose={() => !pending && onClose()}>
      <div className="dialog-form">
        <p>「{project.name}」</p>
        <p>
          开启后，本项目成员预览当前和后续批次时，系统可自动将候选拆法和手选示范的匿名特征、汇总数字发送给外部
          AI，用于比较拆法、归纳偏好和排列修图建议。
        </p>
        <p>不发送项目名称、分子编号、结构式或输入原文。仅在项目资料允许此用途时开启。</p>
        {status ? (
          <div role="status">
            <strong>{modes[status.mode]}</strong>
            {!status.available && <p>外部模型当前不可用，预览仅在本机处理。</p>}
            {status.mode === 'project' && <p>下次预览起生效。可随时关闭，已发出的请求无法撤回。</p>}
            {status.mode === 'batch' && <p>关闭后，已单独批准的批次也停止自动发送。</p>}
          </div>
        ) : problem ? (
          <div className="alert error" role="alert">
            {problem}
          </div>
        ) : (
          <Busy>正在读取设置</Busy>
        )}
        <div className="modal-footer">
          <button type="button" className="button secondary" disabled={pending} onClick={onClose}>
            返回
          </button>
          {problem && (
            <button
              type="button"
              className="button secondary"
              onClick={() => {
                setProblem('')
                retry((n) => n + 1)
              }}
            >
              重新读取
            </button>
          )}
          {status && status.mode !== 'off' && (
            <button
              type="button"
              className="button secondary"
              disabled={pending}
              onClick={() => change(false)}
            >
              关闭自动发送
            </button>
          )}
          {status?.available && status.mode !== 'project' && (
            <button type="button" className="button primary" disabled={pending} onClick={() => change(true)}>
              为本项目开启
            </button>
          )}
        </div>
      </div>
    </Modal>
  )
}

import React from 'react'
import { api } from '../../services/api'
import { draftNames } from '../../app/StageNavigation'
import { versionNumber } from './VersionRecord'

export function canRestore(data, target) {
  const { project, versions, layering_enabled: layering } = data
  const current = versions.find((v) => v.id === project.head_id)
  const accessible = (v) =>
    v &&
    v.project_id === project.id &&
    v.batch_id === data.batch?.id &&
    (v.stage === 1 || v.stage === 3 || (v.stage === 2 && layering === true))
  return !!(
    current &&
    accessible(current) &&
    accessible(target) &&
    target.id !== current.id &&
    versions.some((v) => v.id === target.id && v.stage === target.stage && accessible(v))
  )
}

// The restore endpoint binds the head ID. Approval and manuscript edits may also change in place.
export async function checkCurrent(root, version) {
  const original = version.revision
  const latest = await api(root + '/revisions/' + original.id)
  const { revision } = latest
  if (
    revision.project_id !== original.project_id ||
    revision.id !== original.id ||
    revision.batch_id !== original.batch_id ||
    revision.reviewed_at !== original.reviewed_at ||
    latest.manuscript?.serial !== version.manuscript?.serial
  )
    throw new Error('当前稿的确认状态或正文已变化，请刷新后重新核对。')
}

export function RestoreNotice({ actorLabel, versions, target, current }) {
  return (
    <p>
      {actorLabel}将以{draftNames[target.stage]}
      {versionNumber(versions, target.id)}为基础，新建待确认稿并重新核算。 新稿将成为全组当前稿，原
      {draftNames[current.stage]}
      {versionNumber(versions, current.id)}和原确认记录保留在历史中。
    </p>
  )
}

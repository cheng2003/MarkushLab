import React from 'react'
import { dateTime } from '../../services/api'

export function versionNumber(versions, id) {
  const index = versions.findIndex((item) => item.id === id)
  return index < 0 ? '版本待核实' : '第 ' + (versions.length - index) + ' 版'
}

function reviewerName(revision) {
  if (revision.reviewed_locally) return '本机预览（未记录个人身份）'
  return revision.reviewed_by_name ? '账号「' + revision.reviewed_by_name + '」' : '确认人待核实'
}

export function confirmationName(revision, actor) {
  if (revision.reviewed_locally) return '本机预览已确认（未记录个人身份）'
  if (actor && revision.reviewed_by === actor) return '本人已确认'
  return revision.reviewed_by_name ? reviewerName(revision) + '已确认' : '已确认（确认人待核实）'
}

export function VersionRecord({ revision, versions, actor, history = false }) {
  const restored = Object.hasOwn(revision, 'restored_from')
  if (!revision.reviewed_at && !restored) return null
  const source = revision.restored_from
    ? '恢复自' + versionNumber(versions, revision.restored_from)
    : restored
      ? '恢复来源待核实'
      : ''
  const self = !revision.reviewed_locally && actor && revision.reviewed_by === actor
  const confirmed =
    revision.reviewed_at &&
    [
      history ? confirmationName(revision, actor) : versionNumber(versions, revision.id),
      !history || self ? reviewerName(revision) : '',
      dateTime(revision.reviewed_at),
      revision.review_scope || '确认范围待核实',
    ]
      .filter(Boolean)
      .join(' · ')
  return <small className="muted">{[source, confirmed].filter(Boolean).join(' · ')}</small>
}

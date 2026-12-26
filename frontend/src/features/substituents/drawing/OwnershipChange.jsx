import React from 'react'

function describe(term, slot) {
  if (!term) return '未定位'
  const name = term.kind === 'hydrogen' ? '氢' : term.value
  if (term.alignment !== 'unique') return name + ' · 来源待核'
  const atoms = term.atom_indices.length ? '原子 ' + term.atom_indices.join('、') : '无重原子'
  const anchors = term.attachment_atoms.length ? ' · 锚点 ' + term.attachment_atoms.join('、') : ''
  const anchor = term.attachment_by_slot?.[slot]
  return (
    name +
    ' · ' +
    atoms +
    anchors +
    (term.slots.length > 1 && anchor != null ? ' · ' + slot + ' 连接 ' + anchor : '')
  )
}

function bySlot(terms) {
  return new Map(terms.flatMap((term) => term.slots.map((slot) => [slot, term])))
}

export default function OwnershipChange({ id, change }) {
  const before = bySlot(change.before),
    after = bySlot(change.after)
  const slots = [...new Set([...before.keys(), ...after.keys()])]
    .sort()
    .filter((slot) => describe(before.get(slot), slot) !== describe(after.get(slot), slot))
  return (
    <details className="drawing-summary">
      <summary>
        编号 {id} 与原稿的归属差异 · {slots.join('、') || '来源待核'}
      </summary>
      <small>按原始输入从 0 编号。共用片段的锚点按整段列出。</small>
      {slots.map((slot) => (
        <p key={slot}>
          <b>{slot}</b>
          <br />
          原稿　{describe(before.get(slot), slot)}
          <br />
          所选　{describe(after.get(slot), slot)}
        </p>
      ))}
      {!slots.length && <p>未取得可逐位比较的映射，请对照原稿核实。</p>}
    </details>
  )
}

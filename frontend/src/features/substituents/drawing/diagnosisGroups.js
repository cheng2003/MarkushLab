import { pendingCode, rowLabels } from './drawingStatus.js'

/**
 * @typedef {{ atoms: number[], suggested_core?: string }} Path
 * @typedef {{ kind: string, sites?: string[], core_atoms?: number[], source_atoms?: number[], alternatives?: Path[] }} Diagnosis
 * @typedef {{ code: string, reason?: string, diagnosis?: Diagnosis }} Issue
 * @typedef {Issue & { id: string }} Pending
 * @typedef {{ key: string, title: string, next: string, items: Pending[] }} Group
 */

// A failed lookup or a partial match cannot establish a missing scaffold.
/** @param {Issue} item */
export function diagnosisGuide(item) {
  const category = pendingCode(item.code)
  if (item.diagnosis?.kind === 'stereo_mapping' && category === 'ownership') {
    return {
      key: 'stereo_mapping',
      title: '可还原，归属待核',
      next: '不同的原子对应都能还原原分子的立体结构。先对照原子来源，切换对应方式不会采用或保存。',
    }
  }
  if (category === 'unmatched') {
    if (item.diagnosis?.kind === 'fixed_part') {
      return {
        key: 'fixed_part',
        title: '固定结构不符',
        next: '原分子中找不到这段完整的固定结构。请核对哪些位置应当允许变化，或将这类分子另列通式。',
      }
    }
    if (item.diagnosis?.kind === 'bond_review') {
      return {
        key: 'bond_review',
        title: '需核对键型',
        next: '原子连接能对上，按图中键型未找到对应。闭环可能改变芳香性，请核对高亮部分的单双键和芳香环。',
      }
    }
    if (item.diagnosis?.kind === 'chain_domain') {
      return {
        key: 'chain_domain',
        title: '碳链条件不符',
        next: '核对碳原子数、分支、元素、键型和连接端，确认通式是否允许这段结构。',
      }
    }
    if (item.code === 'chemical_exclusion') {
      return { key: item.code, title: '连接或取值不符', next: '请核对外接键、环和可变原子的限制。' }
    }
    return {
      key: item.code,
      title: '未找到完整拆分',
      next: '尚未定位具体差异。请对照固定结构和连接位置，局部片段有来源不代表整条已经匹配。',
    }
  }
  if (item.code === 'stereo_missing' || item.code === 'stereo_conflict') {
    return {
      key: item.code,
      title: item.code === 'stereo_conflict' ? '构型冲突' : '构型待补全',
      next: '请对照原分子的手性和双键方向，再核对通式中的构型要求。',
    }
  }
  const tips = {
    limited: '搜索未完成，请先重新试算。当前结果不足以判断通式是否不符。',
    failed: '程序未能完成计算。请重试，若仍失败请保留编号交给维护人员。',
    ownership: '请核对候选位置和连接端，归属尚未核清。',
    blocked: '请先检查通式中各变量与固定部分的连接。',
    unknown: '请按编号对照原分子与通式，当前证据不足以确定原因。',
  }
  return { key: category, title: rowLabels[category], next: tips[category] }
}

/** @param {Pending[]} items */
export function diagnosisGroups(items) {
  /** @type {Map<string, Group>} */
  const groups = new Map()
  for (const item of items) {
    const guide = diagnosisGuide(item)
    const group = groups.get(guide.key)
    if (group) group.items.push(item)
    else groups.set(guide.key, { ...guide, items: [item] })
  }
  return [...groups.values()].sort((a, b) => b.items.length - a.items.length)
}

/**
 * Never show a partial atom mask as a validated assignment.
 * @param {number[] | undefined} atoms
 * @param {number} size
 */
export function validAtoms(atoms, size) {
  return Array.isArray(atoms) &&
    new Set(atoms).size === atoms.length &&
    atoms.every((n) => Number.isSafeInteger(n) && n >= 0 && n < size)
    ? atoms
    : []
}

/** @param {Diagnosis | undefined} detail */
export function distinctPaths(detail) {
  const paths = detail?.alternatives
  if (detail?.kind !== 'stereo_mapping' || !Array.isArray(paths) || paths.length < 2) return []
  const seen = new Set()
  for (const path of paths) {
    const atoms = validAtoms(path?.atoms, Number.MAX_SAFE_INTEGER)
    if (!atoms.length) return []
    seen.add([...atoms].sort((a, b) => a - b).join(','))
  }
  return seen.size === paths.length ? paths : []
}

/** @typedef {{auto_ids:string[], families:{ids:string[]}[], pending:Pending[]}} Matching */

/** @param {Matching} result */
function candidates(result) {
  return new Set([...result.auto_ids, ...result.families.flatMap((family) => family.ids)])
}

/**
 * Compare available decompositions independently of the current selections.
 * @param {Matching} original
 * @param {Matching} trial
 */
export function candidateImpact(original, trial) {
  const before = candidates(original)
  const after = candidates(trial)
  const unresolved = new Set(
    original.pending.filter((row) => row.code !== 'invalid_input').map((row) => row.id),
  )
  return {
    gained: [...after].filter((id) => !before.has(id)),
    lost: [...before].filter((id) => !after.has(id)),
    pending: trial.pending
      .filter(
        (row) =>
          row.code !== 'invalid_input' && unresolved.has(row.id) && !before.has(row.id) && !after.has(row.id),
      )
      .map((row) => row.id),
  }
}

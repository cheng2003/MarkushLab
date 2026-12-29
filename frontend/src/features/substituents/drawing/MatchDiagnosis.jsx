import React, { createContext, useContext, useEffect, useRef, useState } from 'react'
import { Mol } from '../../../components/WorkbenchUi'
import { Diagram, Highlight } from './CutDiagram'
import { pendingCode, rowLabels } from './drawingStatus'
import {
  candidateImpact,
  diagnosisGroups,
  diagnosisGuide,
  distinctPaths,
  validAtoms,
} from './diagnosisGroups'
import { EvidenceSites } from './NetworkCheck'
import './MatchDiagnosis.css'

/**
 * @typedef {import('./diagnosisGroups').Pending} Pending
 * @typedef {import('./diagnosisGroups').Matching} Matching
 * @typedef {import('./diagnosisGroups').Group} Group
 * @typedef {{line:number,raw?:string,key:string,problems?:string[]}} Source
 * @typedef {{core:string,x_sites?:number,site_labels?:Record<string,string>}} Formula
 * @typedef {{sites?:string[],position?:number}} Entry
 * @typedef {{id:string,retained:string[]}} Row
 * @typedef {{formula:Formula,onProbe:((core:string)=>void)|null,onEdit?:()=>void,onNetwork:(()=>void)|null}} Actions
 * @typedef {Actions & {records:Map<string,Source>,evidence:Map<Pending,Entry[]>,summary?:{rows:Row[]}|null,blocked?:string,simple?:boolean}} Context
 * @typedef {Context & {items:Pending[],retained?:boolean,reasonFocus:{category:string}|null,anchor:React.RefObject<HTMLDetailsElement|null>,onBack:()=>void}} ListProps
 */

export const ProbeEnabled = createContext(false)

/** @param {{ids?:string[],remaining:Set<string>}} props */
export function EquivalentPathNotice({ ids, remaining }) {
  if (!ids?.length) return null
  const undecided = ids.filter((id) => remaining.has(id))
  return (
    <details className="match-equivalent">
      <summary>环上两种对应方式等价，已合并（{ids.length} 条）</summary>
      <p>已按原分子保留构型，无需选择环的方向。涉及编号为 {ids.join('、')}。</p>
      {!!undecided.length && <p>{undecided.join('、')} 还需确认其他位置的归属或拆分方式。</p>}
    </details>
  )
}

/** @param {{value:string,mode:'source'|'formula',alt:string,xSites?:number,atoms?:number[],site:string}} props */
function ComparisonMap({ value, mode, alt, xSites, atoms, site }) {
  /** @param {{points:number[][]}} catalog */
  function overlay(catalog) {
    const mask = validAtoms(atoms, catalog.points.length)
    return mask.length ? (
      <Highlight catalog={catalog} parts={[{ atoms: mask, site, color: '#da6206' }]} />
    ) : null
  }
  return (
    <Diagram
      {...{ value, mode, alt, xSites }}
      zoom
      onStatus={undefined}
      onMap={undefined}
      onInspect={undefined}
    >
      {overlay}
    </Diagram>
  )
}

/** @param {Actions & {item:Pending,source:Source,entries:Entry[],kept?:string[]}} props */
function Comparison({ item, source, entries, kept, formula, onProbe, onEdit, onNetwork }) {
  const [index, select] = useState(0)
  const probeEnabled = useContext(ProbeEnabled)
  const detail = item.diagnosis
  const sites = detail?.sites?.map((site) => formula.site_labels?.[site] || site).join('、') || ''
  const paths = item.code === 'ownership_pending' && source.raw ? distinctPaths(detail) : []
  const path = paths[index]
  const target = path?.suggested_core
  const sourceAtoms = source.raw ? path?.atoms || detail?.source_atoms : undefined
  const stereo = detail?.kind === 'stereo_mapping'
  return (
    <>
      <div className="match-options">
        {sites && <strong>核对 {sites}</strong>}
        {paths.map((choice, i) => (
          <button
            type="button"
            key={choice.atoms.join(',')}
            aria-pressed={i === index}
            onClick={() => select(i)}
          >
            对应 {i + 1}
          </button>
        ))}
        {path && <span>仅对照 · 高亮为该变量可能对应的原子</span>}
        {kept?.length ? <strong>沿用 {kept.join('、')}</strong> : null}
      </div>
      <div className="preview-pair">
        <div>
          <strong>原分子 {item.id}</strong> · 第 {source.line} 行
          <ComparisonMap
            mode="source"
            value={source.raw || source.key}
            alt={'待核对原分子 ' + item.id}
            atoms={sourceAtoms}
            site={sites}
          />
        </div>
        <div>
          <strong>当前通式</strong>
          {!!detail?.core_atoms?.length && (
            <span>{stereo ? ' · 核对变量与构型' : sites ? ' · 核对变量条件' : ' · 核对高亮的固定结构'}</span>
          )}
          <ComparisonMap
            mode="formula"
            value={formula.core}
            xSites={formula.x_sites || 0}
            alt="待核对通式"
            atoms={detail?.core_atoms}
            site={sites}
          />
        </div>
      </div>
      <div className="preview-tools">
        {probeEnabled && onProbe && target && target !== formula.core && (
          <>
            <button type="button" className="button secondary small" onClick={() => onProbe(target)}>
              按此构型试算整批
            </button>
            <small>将限定通式构型，可能缩小范围。请核对整批变化，可返回原通式，不会自动保存。</small>
          </>
        )}
        {onEdit && (
          <button type="button" className="text-button" onClick={onEdit}>
            回画布检查通式
          </button>
        )}
        {onNetwork && (
          <button type="button" className="text-button" onClick={onNetwork}>
            查看连接检查
          </button>
        )}
      </div>
      {!!entries.length && (
        <details className="match-evidence">
          <summary>片段位置待核对 · {entries.length} 组证据</summary>
          <EvidenceSites entries={entries} />
        </details>
      )}
    </>
  )
}

/** @param {Context & {group:Group}} props */
function Examples({ group, records, summary, evidence, blocked, simple, ...actions }) {
  const [index, select] = useState(0)
  const [limit, more] = useState(6)
  const panel = useRef(/** @type {HTMLDivElement|null} */ (null))
  const items = group.items
  const current = items[index] || items[0]
  const guide = diagnosisGuide(current)
  const source = records.get(current.id)
  const kept = new Map(summary?.rows.map((row) => [row.id, row.retained]))
  return (
    <>
      {!blocked && (
        <div className="preview-comparison" ref={panel} tabIndex={-1}>
          <div className="match-instructions">
            <p>
              {group.key === 'all' && <strong>{guide.title} · </strong>}
              {guide.next}
            </p>
            {items.length > 1 && (
              <div className="match-pages">
                {simple && (
                  <select
                    aria-label="选择对照分子"
                    value={index}
                    onChange={(e) => select(Number(e.target.value))}
                  >
                    {items.map((item, i) => (
                      <option key={item.id} value={i}>
                        编号 {item.id}
                      </option>
                    ))}
                  </select>
                )}
                <button
                  type="button"
                  className="text-button"
                  disabled={!index}
                  onClick={() => select(index - 1)}
                >
                  上一条
                </button>
                <span aria-live="polite">
                  {index + 1} / {items.length}
                </span>
                <button
                  type="button"
                  className="text-button"
                  disabled={index + 1 >= items.length}
                  onClick={() => select(index + 1)}
                >
                  下一条
                </button>
              </div>
            )}
          </div>
          {current.reason && !current.diagnosis && <p>{current.reason}</p>}
          {source?.key && !source.problems?.length ? (
            <Comparison
              key={current.id}
              {...actions}
              item={current}
              source={source}
              entries={evidence.get(current) || []}
              kept={kept.get(current.id)}
            />
          ) : (
            <p>{current.id} · 无可用结构，请核对原始输入。</p>
          )}
        </div>
      )}
      {!simple && (
        <div className="network-grid">
          {items.slice(0, limit).map((item, i) => {
            const row = records.get(item.id)
            const retained = kept.get(item.id)
            const entries = evidence.get(item) || []
            return (
              <div key={item.id} data-current={!blocked && index === i}>
                <b>{item.id}</b>
                <small>原表第 {row?.line} 行</small>
                {row?.key ? (
                  <Mol
                    compact
                    smiles={row.raw || row.key}
                    alt={rowLabels[pendingCode(item.code)] + '结构 ' + item.id}
                    atoms={undefined}
                    ownership={undefined}
                    onEdit={undefined}
                    editLabel={undefined}
                  />
                ) : (
                  <small>无可用结构</small>
                )}
                {!!retained?.length && <small>沿用 {retained.join('、')}</small>}
                {!blocked && !!row?.key && !row.problems?.length && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => {
                      select(i)
                      panel.current?.focus({ preventScroll: true })
                      panel.current?.scrollIntoView({ block: 'nearest' })
                    }}
                  >
                    对照原分子与通式 {item.id}
                    {!!entries.length && ' · ' + entries.length + ' 组证据'}
                  </button>
                )}
              </div>
            )
          })}
        </div>
      )}
      {!simple && items.length > limit && (
        <button type="button" className="text-button" onClick={() => more(limit + 12)}>
          继续查看 · 还有 {items.length - limit} 条
        </button>
      )}
    </>
  )
}

/** @param {{original:{trial?:{result:Matching}}, trial:{result:Matching}}} props */
export function TrialImpact({ original, trial }) {
  if (!original.trial) return null
  const { gained, lost, pending } = candidateImpact(original.trial.result, trial.result)
  const changes = [
    { label: '新增候选', ids: gained },
    { label: '失去候选', ids: lost },
    { label: '仍待核', ids: pending },
  ]
  return (
    <section aria-label="本机试算影响" className="match-impact">
      <strong>与原通式比较</strong>
      {changes.map(({ label, ids }) => (
        <details key={label}>
          <summary>
            {label} {ids.length} 条
          </summary>
          <p>{ids.length ? ids.join('、') : '无对应编号'}</p>
        </details>
      ))}
      <span>候选包含自动匹配和可选拆法。拟采用数量请看保存前的核对结果。</span>
    </section>
  )
}

/** @param {ListProps} props */
export function PendingList({ reasonFocus, items, retained, anchor, onBack, ...context }) {
  const [search, setSearch] = useState('')
  const [category, filter] = useState('')
  const [selected, select] = useState('')
  useEffect(() => {
    if (reasonFocus) {
      setSearch('')
      filter(reasonFocus.category)
      select('')
    }
  }, [reasonFocus])
  const categories = [...new Set(items.map((item) => pendingCode(item.code)))]
  const filtered = items.filter(
    (item) =>
      (!category || category === pendingCode(item.code)) && (!search.trim() || search.trim() === item.id),
  )
  const groups = diagnosisGroups(filtered)
  // Preserve input order across subtypes until the user narrows a status.
  if (groups.length > 1) {
    const all = { key: 'all', title: '全部编号', items: filtered, next: '' }
    if (context.blocked || category || categories.length === 1) groups.unshift(all)
    else groups.push(all)
  }
  const group = groups.find((g) => g.key === selected) || groups[0]
  const title = context.blocked
    ? '受通式影响的编号'
    : retained
      ? '新式未匹配，沿用原式的编号'
      : categories.every((k) => k === 'unmatched')
        ? '未匹配的结构与原因'
        : '本图未采用 · 按原因核对'
  return (
    <details className="drawing-list preview-pending" ref={anchor} open={!context.blocked}>
      <summary>
        {title}（{items.length}）
      </summary>
      <section aria-label="按原因核对" className="match-reasons">
        <div className="preview-tools">
          {!context.blocked &&
            groups.map((g) => (
              <button
                type="button"
                className="match-group"
                key={g.key}
                aria-pressed={group === g}
                onClick={(event) => {
                  select(g.key)
                  if (window.matchMedia('(max-width: 760px), (max-height: 820px)').matches) {
                    event.currentTarget.closest('.match-reasons')?.scrollIntoView({ block: 'start' })
                  }
                }}
              >
                {g.title} <strong>{g.items.length} 条</strong>
              </button>
            ))}
          {items.length > 6 && (
            <input
              type="search"
              placeholder="输入完整编号"
              aria-label="定位异常编号"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          )}
          {categories.length > 1 && (
            <select
              aria-label="筛选待核原因"
              value={category}
              onChange={(e) => {
                filter(e.target.value)
                select('')
              }}
            >
              <option value="">所有原因</option>
              {categories.map((k) => (
                <option key={k} value={k}>
                  {rowLabels[k]} {items.filter((item) => pendingCode(item.code) === k).length} 条
                </option>
              ))}
            </select>
          )}
        </div>
        {group ? (
          <Examples key={JSON.stringify([group.key, category, search.trim()])} group={group} {...context} />
        ) : (
          <p>
            当前筛选没有对应编号。
            <button
              type="button"
              className="text-button"
              onClick={() => {
                setSearch('')
                filter('')
                select('all')
              }}
            >
              查看全部异常
            </button>
          </p>
        )}
        {!context.simple && (
          <button type="button" className="text-button" onClick={onBack}>
            返回匹配预览
          </button>
        )}
      </section>
    </details>
  )
}

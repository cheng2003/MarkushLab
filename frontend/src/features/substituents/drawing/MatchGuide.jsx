import React, { useLayoutEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  ChevronRight,
  GitFork,
  Info,
  ListChecks,
  SearchX,
  SlidersHorizontal,
} from 'lucide-react'
import { DrawingFamily, AutomaticMatches } from './DrawingFamilies'
import { diagnosisGroups } from './diagnosisGroups'
import { rowLabels } from './drawingStatus'
import './MatchGuide.css'

export const GuideContext = React.createContext({
  enabled: false,
  initialRoute: /** @type {string | null} */ (null),
})

/**
 * @typedef {ReturnType<typeof import('./previewTasks').previewRows>[number]} Row
 * @typedef {import('./drawingTypes').Family} Family
 * @typedef {{families:Family[],pending:import('./diagnosisGroups').Pending[],equivalent_path_ids?:string[],core:string,x_sites?:number,auto:Record<string,string[]>,stereo_rings?:object}} Result
 * @typedef {Omit<React.ComponentProps<typeof DrawingFamily>, 'family'|'index'|'compact'|'singleOnly'|'initialSample'|'initiallyOpen'>} Controls
 * @typedef {{go:(route:string)=>void, result:Result, expectedHead?:string|null, retained?:number, canCheck:boolean,onCheck:()=>void,onLinked:()=>void,canBatchFragments:boolean,onEdit?:(()=>void)|undefined,suggestions?:React.ReactNode}} Summary
 * @typedef {Record<'automatic'|'pending'|'selected'|'issues'|'other',Row[]>} Groups
 * @typedef {[Row[],string,typeof Info,string,string,string,string]} Bucket
 * @typedef {[string,string,string,()=>void]} Action
 */

// Count each input once, even if the draft also retains a previous assignment.
/** @param {Row[]} rows */
function partition(rows) {
  /** @type {Groups} */
  const groups = { automatic: [], pending: [], selected: [], issues: [], other: [] }
  const diagnoses = new Set(['unmatched', 'ownership', 'unknown', 'limited', 'failed', 'blocked'])
  for (const row of rows) {
    if (diagnoses.has(row.code)) groups.issues.push(row)
    else if (row.code === 'automatic' || row.code === 'pending' || row.code === 'selected')
      groups[row.code].push(row)
    else groups.other.push(row)
  }
  return groups
}

/** @param {Row[]} rows */
function notices(rows) {
  const totals = /** @type {Map<Row['code'],number>} */ (new Map())
  for (const { code } of rows) totals.set(code, (totals.get(code) || 0) + 1)
  return [...totals].map(([code, n]) => rowLabels[code] + ' ' + n + ' 个').join('、')
}

/** @param {Summary & {groups:Groups,total:number}} props */
function Overview({
  groups,
  total,
  result,
  go,
  canCheck,
  onCheck,
  onLinked,
  canBatchFragments,
  suggestions,
  expectedHead,
  retained = 0,
}) {
  const { automatic, pending, selected, issues, other } = groups
  const hint = /** @type {{'data-grouped'?:string,'data-interactive'?:string}|undefined} */ (
    React.isValidElement(suggestions) ? suggestions.props : undefined
  )
  const grouped = hint?.['data-grouped'] === 'true'
  const interactiveSuggestion = hint?.['data-interactive'] === 'true'
  const reasons = diagnosisGroups(result.pending.filter((item) => item.code !== 'invalid_input'))
  const missed = issues.every((row) => row.code === 'unmatched')
  const linked = other.filter((row) => row.code === 'linked').length
  const multiple = new Set(result.families.filter((f) => f.options.length > 1).flatMap((f) => f.ids))
  const split = pending.every((row) => multiple.has(row.id))
  /** @type {Bucket[]} */
  const buckets = [
    [automatic, '自动匹配', CheckCircle2, '系统已确定拆法，可以直接查看结果', '查看结果', 'auto', '#188266'],
    [selected, '已选拆法', ListChecks, '已计入本次预览，保存前还可以改选', '查看选择', 'selected', '#4083b9'],
    [
      pending,
      '待选拆法',
      GitFork,
      grouped
        ? '已为 ' +
          (automatic.length + selected.length + pending.length) +
          ' 个分子找到拆法。下方可批量确认，也可逐个核对。'
        : split
          ? '有多种可行的拆法，需要你确认各位置的取值'
          : '已有候选，请确认各位置的取值',
      grouped ? '开始核对' : '逐个选择',
      'choose',
      '#d08a21',
    ],
    [
      issues,
      missed ? '未匹配' : '需查原因',
      SearchX,
      reasons.length === 1 && reasons[0].key === 'fixed_part'
        ? '原分子中找不到通式要求的完整固定结构'
        : reasons
            .slice(0, 3)
            .map((r) => r.title + ' ' + r.items.length + ' 个')
            .join('、') + (reasons.length > 3 ? ' 等' : ''),
      '查看原因',
      'reasons',
      '#c65a53',
    ],
    [other, '其他状态', Info, notices(other), '查看详情', 'full', '#697e91'],
  ]
  const steps = buckets.filter(([items]) => items.length)
  let position = 0
  const stops = steps.map(([items, , , , , , color]) => {
    const left = position
    position += (100 * items.length) / total
    return color + ' ' + left + '% ' + position + '%'
  })
  /** @type {Action} */
  const next = pending.length
    ? [
        '先确认 ' + pending.length + ' 个分子的拆法',
        (!other.length && automatic.length + selected.length
          ? '已为 ' + (automatic.length + selected.length + pending.length) + ' 个分子找到拆法。'
          : '') + (suggestions ? '也可逐个选择，已选的会保留。' : '一次核对一个，选好后自动继续。'),
        '开始核对',
        () => go('choose'),
      ]
    : linked
      ? [
          '还有 ' + linked + ' 个分子需要联选',
          '同一个分子有多处需要选择，请在片段中继续确认。',
          '继续联选',
          onLinked,
        ]
      : issues.length
        ? [
            '还有 ' + issues.length + ' 个分子需要核对原因',
            '对照原分子和通式，再决定是否需要修改通式。',
            '核对原因',
            () => go('reasons'),
          ]
        : other.length || !canCheck
          ? ['请核对其他状态', '在全部工具中查看编号和处理方式。', '查看全部去向', () => go('full')]
          : ['拆法已确定', '先检查保存会影响哪些编号，再决定是否保存。', '检查保存影响', onCheck]
  const equivalent = result.equivalent_path_ids?.length
  return (
    <section className="match-hub" aria-label="匹配总览">
      <div className="match-dashboard">
        <div
          className="match-donut"
          style={{ background: stops.length ? 'conic-gradient(' + stops.join(',') + ')' : undefined }}
        >
          <div>
            <strong>{total}</strong>
            <span>个输入分子</span>
          </div>
        </div>
        <div className="match-buckets">
          {steps.map(([items, title, Icon, description, action, target, color]) => (
            <div key={target} className="match-bucket">
              <Icon size={21} color={color} aria-hidden="true" />
              <div>
                <strong>
                  {title} <b>{items.length}</b> 个
                </strong>
                <p>{description}</p>
              </div>
              <div className="match-bucket-actions">
                {target === 'choose' && canBatchFragments && items.length > 1 && (
                  <button type="button" className="text-button" onClick={onLinked}>
                    按片段批量处理
                  </button>
                )}
                <button type="button" className="text-button" onClick={() => go(target)}>
                  {action}
                  <ChevronRight size={15} aria-hidden="true" />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
      {!!equivalent && (
        <div className="match-tip">
          <Info size={16} aria-hidden="true" />
          其中 {equivalent} 个分子的环正反两个方向等价，系统已自动处理，不用再选方向。
        </div>
      )}
      {expectedHead && (
        <div className="match-tip">
          以上只统计这张通式。{retained > 0 ? '有 ' + retained + ' 个分子沿用原稿。' : ''}
          整稿结果请在保存前核对。
        </div>
      )}
      <div className="match-provenance">
        <Info size={15} aria-hidden="true" />
        本机算法负责匹配、原因诊断与切口生成。AI 可协助比较已有拆法或评估修图方向。
      </div>
      {suggestions}
      {!grouped && (
        <div className="match-next">
          <div>
            <strong>{next[0]}</strong>
            <p>{next[1]}</p>
          </div>
          <div className="match-next-actions">
            <button
              type="button"
              className={interactiveSuggestion ? 'button secondary' : 'button primary'}
              onClick={next[3]}
            >
              {next[2]}
              <ArrowRight size={17} aria-hidden="true" />
            </button>
          </div>
        </div>
      )}
    </section>
  )
}

/** @param {{rows:Row[], result:Result, familyProps:Controls, go: Summary['go'], selected:boolean}} props */
function ReviewOne({ rows, result, familyProps, go, selected }) {
  const items = rows.filter((row) => row.code === 'pending' || row.code === 'selected')
  const [current, setCurrent] = useState(
    () => items.find((row) => row.code === (selected ? 'selected' : 'pending'))?.id,
  )
  const index = Math.max(
    0,
    items.findIndex((row) => row.id === current),
  )
  const id = items[index]?.id
  const family = result.families.find((f) => f.ids.includes(id))
  const body = useRef(/** @type {HTMLElement|null} */ (null))
  useLayoutEffect(() => {
    body.current?.focus({ preventScroll: true })
    body.current?.closest('.modal')?.scrollTo(0, 0)
  }, [id])
  if (!family) return <p>请返回总览查看当前状态。</p>
  const pending = items.filter((row) => row.code === 'pending')
  /** @param {string[]} _ @param {string} option */
  function choose(_, option) {
    familyProps.onChoose([id], option, true)
    const rest = items.slice(index + 1).concat(items.slice(0, index))
    const next = rest.find((row) => row.code === 'pending')
    if (next) setCurrent(next.id)
    else go('home')
  }
  return (
    <section ref={body} tabIndex={-1} className="match-choice" aria-label="逐个确认拆分">
      <div className="match-pager">
        <strong aria-live="polite">还需确认 {pending.length} 个</strong>
        <label>
          分子编号{' '}
          <select value={id} onChange={(e) => setCurrent(e.target.value)}>
            {items.map((row) => (
              <option key={row.id} value={row.id}>
                {row.id}
                {row.code === 'selected' ? ' · 已选' : ''}
              </option>
            ))}
          </select>
        </label>
        <span>
          {index + 1} / {items.length}
        </span>
        <button
          type="button"
          className="text-button"
          disabled={!index}
          onClick={() => setCurrent(items[index - 1].id)}
        >
          上一个
        </button>
        <button
          type="button"
          className="text-button"
          disabled={index === items.length - 1}
          onClick={() => setCurrent(items[index + 1].id)}
        >
          下一个
        </button>
      </div>
      <DrawingFamily
        {...familyProps}
        compact
        index={index}
        initiallyOpen
        singleOnly
        key={id}
        initialSample={id}
        family={{ ...family, ids: [id], guideFormula: result }}
        resumeAt={null}
        onChoose={choose}
      />
    </section>
  )
}

/** @param {Summary & {rows:Row[],route:string,count:number,familyProps:Controls,pendingList:React.ReactNode,warnings:React.ReactNode,onStash:(()=>void)|null}} props */
export default function MatchGuide({
  route,
  go,
  rows,
  familyProps,
  result,
  pendingList,
  onStash,
  warnings,
  ...summary
}) {
  const groups = partition(rows)
  const home = route === 'home'
  const ref = useRef(/** @type {HTMLDivElement|null} */ (null))
  useLayoutEffect(() => {
    if (route !== 'choose' && route !== 'selected') ref.current?.focus({ preventScroll: true })
    ref.current?.closest('.modal')?.scrollTo(0, 0)
  }, [route])
  const n = summary.count
  return (
    <div className="match-route" ref={ref} tabIndex={-1}>
      <div className="match-nav">
        {!home && (
          <button type="button" className="text-button" onClick={() => go('home')}>
            <ArrowLeft size={15} aria-hidden="true" />
            返回总览
          </button>
        )}
        <span>{summary.expectedHead ? '基于当前稿 · ' : ''}本次预览尚未保存</span>
        {home && summary.onEdit && groups.issues.length > 0 && (
          <button type="button" className="text-button" onClick={summary.onEdit}>
            回画布修改
          </button>
        )}
        <button type="button" className="text-button" onClick={() => go('full')}>
          <SlidersHorizontal size={15} aria-hidden="true" />
          全部工具
        </button>
      </div>
      {warnings}
      {home && <Overview {...summary} groups={groups} total={rows.length} result={result} go={go} />}
      {(route === 'choose' || route === 'selected') && (
        <ReviewOne
          rows={rows}
          result={result}
          familyProps={familyProps}
          go={go}
          selected={route === 'selected'}
        />
      )}
      {route === 'reasons' && pendingList}
      {route === 'auto' && (
        <section aria-label="已确定的拆分">
          <h3>自动匹配的分子</h3>
          <AutomaticMatches
            {...familyProps}
            variants={result.stereo_rings}
            assignments={result.auto}
            ids={groups.automatic.map((r) => r.id)}
            onExclude={undefined}
          />
        </section>
      )}
      <div className="match-actions">
        <span>
          本图拟采用 {n} / {rows.length} 个
          {n > 0 && n < rows.length && (summary.expectedHead ? ' · 请核对原稿沿用情况' : ' · 仅为部分稿')}
        </span>
        {onStash && (
          <button type="button" className="button secondary" onClick={onStash}>
            暂存并退出
          </button>
        )}
        {summary.canCheck &&
          (!home || groups.pending.length + groups.issues.length + groups.other.length > 0) && (
            <button type="button" className="button secondary" onClick={summary.onCheck}>
              检查保存影响
            </button>
          )}
      </div>
    </div>
  )
}

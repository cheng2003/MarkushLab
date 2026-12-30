import React, { useEffect, useMemo, useState } from 'react'
import { Mol } from '../../../components/WorkbenchUi'
import { previewRequest } from '../../../services/aiPreview'
import { Diagram, BondLayer } from './CutDiagram'
import { ComparedFragments } from './DrawingReview'
import './PreviewAgent.css'

/**
 * @typedef {import('./drawingTypes').DrawingChoice} Pick
 * @typedef {{picks:Pick[],extras:number|null,menu?:number|null,sampled_extras?:number|null}} Plan
 * @typedef {Plan & {label:string,values:number,largest:number,reused:number,support:number,linker:number,profile?:{path:number,side:number,aligned:number,divergent:number}}} Option
 * @typedef {{ids:string[],options:Option[],recommended:number,total:number,ai?:boolean,compared_by_model?:boolean,model_eligible?:boolean,blocked?:boolean}} Group
 * @typedef {{core:string,x_sites?:number}} Formula
 * @typedef {Formula & {reason:string, gained:string[],lost:string[],changed:string[],before:number,after:number,pending:{id:string}[],before_extras:number|null,extra_count:number|null,preserved:boolean,atom_choices:Record<string,string[]>|null}} RepairOption
 * @typedef {{groups:Group[],repairs:RepairOption[],combined?:Plan,warning?:string,used_model?:boolean,uncompared_ids?:string[],limited?:boolean,review_needed?:boolean}} Report
 * @typedef {{id:string,structure?:string,labels:string[],rows:{id:string,ring_pending?:boolean,ring?:object}[],cuts:{options_by_id:Record<string,string[]>,segments:object[],bonds:object[]}[]}} Piece
 * @typedef {{records:Map<string,{key:string}>,book?:{fragments:Piece[]}|null,rings?:object}} Context
 * @typedef {(core:string,probe:boolean,atoms:RepairOption['atom_choices'])=>void} Retry
 * @typedef {{path:string,trial:{jobId:string,result:Formula,report?:{preview_ai?:boolean,preview_grant?:string}},expectedHead:string|null,context:Context,busy:boolean,canRepair:boolean,unchanged:boolean,untouched:(id:string)=>boolean,onApply:(plan:Plan)=>void,retryCore:Retry,show:boolean,enabled:boolean}} Props
 */
const idleImage = { atoms: undefined, ownership: undefined, onEdit: undefined, editLabel: undefined }
/** @param {number|null} value */
function scope(value) {
  return value == null ? '组合范围待核' : '清单外组合 ' + value + ' 个'
}

/** @param {{item:RepairOption,result:Formula,context:Context,onTry:Retry,disabled:boolean}} props */
function Repair({ item, result, context, onTry, disabled }) {
  const [opened, setOpened] = useState(false)
  const id = item.gained[0]
  const missed = context.records.get(id)
  return (
    <details onToggle={(event) => setOpened(event.currentTarget.open)}>
      <summary>{item.reason}</summary>
      {opened && (
        <>
          <div className="agent-pictures">
            <figure>
              <Mol {...idleImage} monochrome smiles={result.core} xSites={result.x_sites} alt="修复前通式" />
              <figcaption>当前图 · 自动 {item.before} 条</figcaption>
            </figure>
            {missed && (
              <figure>
                <Mol {...idleImage} smiles={missed.key} alt="新增匹配的原分子" />
                <figcaption>原分子 {id}</figcaption>
              </figure>
            )}
            <figure>
              <Mol {...idleImage} monochrome smiles={item.core} xSites={item.x_sites} alt="修复候选通式" />
              <figcaption>试算图 · 自动 {item.after} 条</figcaption>
            </figure>
          </div>
          <p>
            新增 {item.gained.join('、')} · 原匹配丢失 {item.lost.length} 条 · 原取代基归属改变{' '}
            {item.changed.length} 条
          </p>
          <p>
            原图{scope(item.before_extras)}，试算图{scope(item.extra_count)}。
            {item.pending.length > 0 ? '尚未解决 ' + item.pending.map((r) => r.id).join('、') + '。' : ''}
          </p>
          <button
            type="button"
            className="button secondary small"
            disabled={disabled || !item.preserved}
            onClick={() => onTry(item.core, true, item.atom_choices)}
          >
            试用这张图
          </button>
          <small> 重新匹配后可返回原图，不会直接保存。</small>
        </>
      )}
    </details>
  )
}

/** Use the same complete fragments and port indices as the manual cutter.
 * @param {Context} context
 */
function withCuts(context) {
  /** @param {string} id @param {string} option */
  function cutPreview(id, option) {
    return context.book?.fragments.flatMap((item) => {
      const source = item.rows.find((row) => row.id === id)
      if (!item.structure || !source || source.ring_pending || source.ring) return []
      const matches = item.cuts.filter((c) => c.options_by_id[id]?.includes(option))
      if (matches.length !== 1 || !matches[0].bonds?.length) return []
      const cut = matches[0]
      return [
        <div key={item.id} className="agent-cut">
          <Diagram
            value={item.structure}
            alt={item.labels.join('—') + ' 的切口对照'}
            onStatus={undefined}
            onMap={undefined}
            onInspect={undefined}
          >
            {
              /** @param {object} catalog */ (catalog) => (
                <BondLayer
                  catalog={catalog}
                  parts={cut.segments}
                  choices={cut.bonds}
                  chosen={cut.bonds}
                  preview
                  labels={item.labels}
                  pins={undefined}
                  disabled={() => true}
                  select={() => {}}
                />
              )
            }
          </Diagram>
        </div>,
      ]
    })
  }
  return { ...context, cutPreview }
}

/** @param {Option} picked @param {Option[]} all */
function reason(picked, all) {
  const others = all.filter((item) => item !== picked)
  if (
    picked.extras != null &&
    others.every((o) => o.extras != null && picked.extras != null && picked.extras < o.extras)
  )
    return '这组拆法引入的清单外组合较少。'
  if (
    picked.menu != null &&
    others.every((o) => o.menu != null && picked.menu != null && picked.menu < o.menu)
  )
    return '这组拆法需要检查的取值组合较少。'
  if (others.every((o) => picked.reused > o.reused)) return '这组拆法沿用了更多已匹配分子在相同位置的取值。'
  if (others.every((o) => picked.support > o.support)) return '相同位置的这些取值在其他分子的候选中更常见。'
  if (others.every((o) => picked.largest < o.largest)) return '这样拆可以避免单个取代基过大。'
  if (others.every((o) => picked.linker < o.linker)) return '这样拆可以让两端相连的片段更短。'
  if (
    picked.profile &&
    others.every(
      (o) =>
        o.profile &&
        picked.profile &&
        (o.profile.divergent > picked.profile.divergent ||
          (o.profile.divergent === picked.profile.divergent && o.profile.aligned < picked.profile.aligned)),
    )
  )
    return '改变的连接段与已匹配分子在相同位置的长度更一致。'
  return '请核对相同位置的取值和连接方式，确认符合你的意图。'
}

/** @param {{group:Group,context:Context,disabled:boolean,onApply:Props['onApply'],index:number,unchanged:boolean}} props */
function Recommendation({ group, context, disabled, onApply, index, unchanged }) {
  const [selection, setSelection] = useState(group.recommended)
  const [open, setOpen] = useState(false)
  const picked = group.options[selection - 1]
  const plans = group.options.map((option, i) => ({
    proposal: option,
    trial: option.label.startsWith('拆法 ') ? Number(option.label.slice(3)) : i + 1,
  }))
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>
        第 {index + 1} 组 · {group.ids.length} 条　
        {group.recommended
          ? (group.ai ? 'AI 推荐' : '建议') + group.options[group.recommended - 1].label
          : group.blocked
            ? '整批核对未通过，请单独检查'
            : group.compared_by_model
              ? 'AI 比较后仍需你选'
              : '两种以上拆法得分相同，请看差别后再选'}
      </summary>
      {open && (
        <>
          <p>
            {!!group.recommended && reason(group.options[group.recommended - 1], group.options)}
            涉及 {group.ids.join('、')}。
            {group.total > plans.length ? '此处仅对比部分已核方案，其他拆法可单独查看。' : ''}
          </p>
          <ComparedFragments
            context={withCuts(context)}
            plans={plans}
            selected={plans[selection - 1]?.trial}
            choose={
              /** @param {{trial:number}} p */ (p) =>
                setSelection(plans.findIndex((item) => item.trial === p.trial) + 1)
            }
          />
          {picked ? (
            <>
              <p>
                正在查看{picked.label}，尚未填入。
                {selection !== group.recommended && !!group.recommended && '整批填入仍按原推荐。'}取值{' '}
                {picked.values} 种 · 最大片段 {picked.largest} 个重原子 · 同位复用 {picked.reused} 种 ·
                其他分子候选中出现 {picked.support} 次 ·{' '}
                {picked.profile && (picked.profile.path > 0 || picked.profile.side > 0) && (
                  <>
                    变化的双端片段中，连接路径共 {picked.profile.path} 个重原子，路径外 {picked.profile.side}{' '}
                    个 ·{' '}
                  </>
                )}
                {unchanged && picked.menu != null && '本次需查 ' + picked.menu + ' 种取值组合 · '}
                {unchanged ? scope(picked.extras) : '已改选，组合范围待重核'}
              </p>
              <button
                type="button"
                className="button secondary small"
                disabled={disabled || group.blocked}
                onClick={() => onApply(picked)}
              >
                将此拆法填入 {group.ids.length} 条
              </button>
            </>
          ) : (
            <p>先点上面的方案查看分配结果，再决定要填入哪种拆法。</p>
          )}
        </>
      )}
    </details>
  )
}

/** @param {Props} props */
export function usePreviewAgent({
  path,
  trial,
  expectedHead,
  context,
  busy,
  canRepair,
  unchanged,
  untouched,
  onApply,
  retryCore,
  show,
  enabled,
}) {
  const allowed = trial.report?.preview_ai === true
  const grant = trial.report?.preview_grant
  const [output, setOutput] = useState(/** @type {{current:object,data:Report}|null} */ (null))
  const [stopped, stop] = useState(false)
  const current = useMemo(
    () => ({ path, id: trial.jobId, expectedHead, allowed, grant }),
    [path, trial.jobId, expectedHead, allowed, grant],
  )
  const report = current === output?.current ? output.data : null
  const sent = React.useRef(new WeakSet())
  const load = enabled && unchanged && !stopped && !report
  useEffect(() => {
    if (!load) return
    const controller = new AbortController()
    const signal = controller.signal
    const run = async () => {
      const external = current.allowed && !sent.current.has(current)
      if (external) sent.current.add(current)
      const body = {
        job_id: current.id,
        expected_head: current.expectedHead,
        use_model: external,
        consent: false,
      }
      try {
        const data = await previewRequest(current.path + '/agent', body, signal, () => {}, current.grant)
        if (current.allowed && !external) data.warning = '前次分析已中止，现仅显示本机结果。'
        if (!signal.aborted) setOutput({ current, data })
      } catch (error) {
        if (!signal.aborted)
          setOutput({
            current,
            data: {
              warning:
                error instanceof Error && 'status' in error && error.status === 409
                  ? '基础稿或权限已变化，请重新预览。'
                  : '未取得整批建议，仍可核对原有拆法。',
              groups: [],
              repairs: [],
            },
          })
      }
    }
    const timer = window.setTimeout(run, 160)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [current, load])
  if (!show || stopped || !enabled) return null
  if (load)
    return (
      <section className="preview-agent agent-progress" aria-label="整批处理建议" role="status">
        <div>
          <span>正在整理候选、核验拆法，可继续操作</span>
        </div>
        <button type="button" className="text-button" onClick={() => stop(true)}>
          停止分析
        </button>
      </section>
    )
  if (!report) return null
  const groups = report.groups.filter((g) => g.ids.every(untouched))
  const held = report.groups.reduce((count, group) => {
    const pending = group.ids.filter(untouched).length
    return count + (pending < group.ids.length ? pending : 0)
  }, 0)
  const overBudget = report.used_model
    ? groups.reduce((n, g) => n + (g.model_eligible && !g.compared_by_model ? g.ids.length : 0), 0)
    : 0
  const repairs = canRepair && unchanged ? report.repairs : []
  const combined = unchanged && groups.length === report.groups.length ? report.combined : null
  const remaining = groups.reduce((sum, g) => sum + g.ids.length, 0)
  const suggested = groups.reduce((sum, g) => sum + (g.recommended ? g.ids.length : 0), 0)
  const ai = groups.reduce((n, g) => n + (g.ai && g.recommended ? g.ids.length : 0), 0)
  const compared = groups.reduce((n, g) => n + (g.compared_by_model ? g.ids.length : 0), 0)
  // Permission does not prove delivery. An invalid model reply also leaves used_model false.
  const repairAssessed = report.used_model && (repairs.length > 0 || report.review_needed)
  const skipped = report.uncompared_ids?.filter(untouched).length || 0
  const incomplete = groups.some((g) => g.total > g.options.length)
  if (
    !groups.length &&
    !held &&
    !repairs.length &&
    (!unchanged || (!report.warning && !skipped && !report.review_needed))
  )
    return null
  return (
    <section
      className="preview-agent"
      aria-label="整批处理建议"
      data-grouped={groups.length ? 'true' : undefined}
      data-interactive={groups.length || repairs.length ? 'true' : undefined}
    >
      {report.warning && <p role="status">{report.warning}</p>}
      {!!repairs.length && (
        <>
          <div className="agent-heading">
            <span className={repairAssessed ? 'agent-badge is-ai' : 'agent-badge is-local'}>
              {repairAssessed ? 'AI 已评估修图方向 · 本机试算不保存' : '本机修图候选 · 试算不保存'}
            </span>
            <strong>可先调整通式</strong>
          </div>
          {repairs.map((item) => (
            <Repair
              key={item.core}
              {...{ item, context, disabled: busy }}
              result={trial.result}
              onTry={retryCore}
            />
          ))}
        </>
      )}
      {unchanged && report.review_needed && (
        <small>
          {repairAssessed && 'AI 已评估修图方向。'}
          暂未找到能保留原归属的修复图，请查看未匹配原因。原图保持不变。
        </small>
      )}
      {!!groups.length && (
        <>
          <div className="agent-top">
            <div>
              <span className={compared ? 'agent-badge is-ai' : 'agent-badge is-local'}>
                {compared
                  ? 'AI 已比较拆法 · 本机核验切口与回拼'
                  : allowed
                    ? '当前按本机排序'
                    : '仅本机排序 · 未调用 AI'}
              </span>
              <strong>
                {remaining} 条可按 {groups.length} 组确认
              </strong>
              <small>
                {compared
                  ? 'AI 已比较 ' + compared + ' 条，推荐 ' + ai + ' 条。'
                  : suggested
                    ? '本机建议。'
                    : '本机已分组。'}
                {suggested ? '已预选 ' + suggested + ' 条。' : '没有可直接填入的推荐。'}
                {remaining > suggested && '还需按组选择 ' + (remaining - suggested) + ' 条。'}
                {!combined && !!suggested && '展开对照，逐组填入后再核对范围。'}
              </small>
            </div>
            {combined && (
              <button
                type="button"
                className="button primary small"
                disabled={busy}
                onClick={() => onApply(combined)}
              >
                填入{groups.length === 1 ? '' : '全部'}推荐拆法（{suggested} 条）
              </button>
            )}
          </div>
          <details className="agent-compare">
            <summary>对照各组拆法</summary>
            {groups.map((group, i) => (
              <Recommendation
                key={group.ids[0]}
                {...{ group, context, onApply, unchanged }}
                disabled={busy}
                index={i}
              />
            ))}
          </details>
          {!!combined && (
            <small>
              整批试算 · {scope(combined.extras)}
              {combined.extras == null &&
                !!combined.sampled_extras &&
                '，已发现至少 ' + combined.sampled_extras + ' 个清单外组合'}
              。{combined.extras !== 0 && '保存前请核对取值搭配。'}填入后可改选、可撤销，确认保存后才会建稿。
            </small>
          )}
        </>
      )}
      {!!overBudget && <small>另有 {overBudget} 条超出本轮 AI 比较容量，保留本机排序。</small>}
      {!!held && <small>同组已有操作，另有 {held} 条请单独核对。</small>}
      {!!skipped && <small>另有 {skipped} 条未完成比较，请在下方核对。</small>}
      {incomplete && <small>部分组仍有其他拆法，可在单条核对时查看。</small>}
    </section>
  )
}

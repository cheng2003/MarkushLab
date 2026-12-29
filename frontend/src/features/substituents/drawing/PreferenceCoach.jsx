import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { previewRequest } from '../../../services/aiPreview'
import { VerifiedPicks } from './DrawingReview'
import { coachExamples, parseRule, projectKey, proposePreference } from './coachPreview.js'

/** @import * as Coach from './coachPreview.js' */
/**
 * @typedef {{root:string,actor:string,path:string,trial:Coach.Trial,base:Coach.Base,manual:[string,string][],targets:Set<string>,context:object,busy:unknown,allowAI?:boolean,onApply:(plan:Coach.Plan)=>void}} Props
 * @typedef {{base:Coach.Base,examples:string[],targets:string[],saved:Coach.ProjectRule|null,allowAI:boolean,grant?:string}} Attempt
 */

/** @param {string|null} key */
function readRule(key) {
  try {
    return key ? parseRule(window.localStorage.getItem(key)) : null
  } catch {
    return null
  }
}

/** @param {{plan: Coach.Plan}} props */
function Explanation({ plan }) {
  const conditions = Object.entries(plan.conditions || {})
  return (
    <>
      <p>
        {plan.rule_description || '仅匹配相同的切口环境及共同条件。'} 另有 {plan.remaining} 条仍需核对。
      </p>
      {!!conditions.length && (
        <details>
          <summary>核对共同条件</summary>
          {conditions.map(([site, words]) => (
            <p key={site}>
              {site} · {words.join('、')}
            </p>
          ))}
        </details>
      )}
      {!!plan.ownership_changes?.length && (
        <p className="drawing-risk">涉及原分配变化，请逐条核对 {plan.ownership_changes.join('、')}</p>
      )}
      {Object.entries(plan.reasons || {}).map(([reason, ids]) => (
        <details key={reason}>
          <summary>
            {reason} · {ids.length} 条
          </summary>
          {ids.join('、')}
        </details>
      ))}
      <small>仅填入尚未选择的编号，保留手选和例外。可撤销批填，确认保存后才会建稿。</small>
    </>
  )
}

/**
 * A new key unmounts the whole attempt, including when a change is undone.
 * The batch grant is never copied into storage or a saved draft.
 * @param {{snapshot:string,path:string,sent:Set<string>,context:object,onApply:Props['onApply'],remembered:Coach.ProjectRule|null,onRemember:((rule:Coach.ProjectRule)=>void)|null}} props
 */
function AttemptPreview({ snapshot, path, sent, context, onApply, remembered, onRemember }) {
  const [result, setResult] = useState(/** @type {Coach.Suggestion|null} */ (null))
  const [stage, setStage] = useState('正在本机核对完整切口…')
  const [stopped, setStopped] = useState(false)
  useLayoutEffect(() => {
    if (stopped) return
    /** @type {Attempt} */
    const { base, examples, targets, saved, allowAI, grant } = JSON.parse(snapshot)
    const key = JSON.stringify([base.job_id, examples, base.selections])
    const controller = new AbortController()
    const { signal } = controller
    const timer = window.setTimeout(async () => {
      try {
        const answer = await proposePreference({
          base,
          examples,
          targets: new Set(targets),
          saved,
          allowAI: allowAI && !sent.has(key),
          signal,
          send: (body) => {
            if ('use_model' in body && body.use_model) {
              sent.add(key)
              setStage('AI 正在比较匿名规则和汇总计数…')
            } else setStage('正在本机核对完整切口…')
            return previewRequest(path + '/learn', body, signal, () => {}, grant)
          },
        })
        if (!signal.aborted) setResult(answer)
      } catch {
        if (!signal.aborted) setResult({ message: '本次归纳未完成，已保留现有选择。请继续逐条核对。' })
      }
    }, 450)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [snapshot, path, sent, stopped])
  if (stopped) return <p>已停止本次归纳，保留当前选择。</p>
  const plan = result?.plan
  const rule = plan?.project_rule && parseRule(JSON.stringify(plan.project_rule))
  return (
    <>
      <p role="status">{result?.message || stage}</p>
      {!result && (
        <button type="button" className="text-button" onClick={() => setStopped(true)}>
          停止本次归纳
        </button>
      )}
      {plan && (
        <>
          <Explanation plan={plan} />
          {rule && onRemember && JSON.stringify(rule) !== JSON.stringify(remembered) && (
            <>
              <button type="button" className="text-button" onClick={() => onRemember(rule)}>
                {remembered ? '替换本项目记住的规则' : '仅本项目记住这条规则'}
              </button>
              <small> 仅本浏览器当前账号使用。只保留匿名规则摘要，再次遇到相同通式会在本机复核。</small>
            </>
          )}
          <VerifiedPicks plan={plan} context={context} onPick={onApply}>
            确认填入 {plan.ids.length} 条未选
          </VerifiedPicks>
        </>
      )}
    </>
  )
}

/** @param {Props & {storageKey:string|null}} props */
function ScopedCoach({ storageKey, path, trial, base, manual, targets, context, busy, allowAI, onApply }) {
  const [rule, setRule] = useState(() => readRule(storageKey))
  const [status, setStatus] = useState('')
  const sent = useRef(new Set())
  useEffect(() => {
    /** @param {StorageEvent} event */
    function refresh(event) {
      if (!event.key || event.key === storageKey) {
        setRule(readRule(storageKey))
        setStatus('')
      }
    }
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [storageKey])
  /** @param {Coach.ProjectRule|null} next */
  function store(next) {
    if (!storageKey) return
    try {
      if (next) window.localStorage.setItem(storageKey, JSON.stringify(next))
      else window.localStorage.removeItem(storageKey)
      setRule(next)
      setStatus(next ? '已在本机记住这条项目规则。' : '已忘记这条项目规则。')
    } catch {
      setStatus('浏览器未允许更改项目偏好。')
    }
  }
  const examples = coachExamples(trial, base, manual)
  const saved = examples.length < 2 ? rule : null
  const rememberable = storageKey && examples.length >= 2
  if (busy || (!saved && examples.length < 2 && !status)) return null
  const ai = !!storageKey && !saved && !trial.restored && allowAI === true && trial.report?.lesson_ai === true
  const snapshot = JSON.stringify({
    base,
    examples,
    targets: [...targets],
    saved,
    allowAI: ai,
    grant: trial.report?.preview_grant,
  })
  return (
    <section className="drawing-review" aria-label="拆分偏好建议">
      {(saved || examples.length >= 2) && (
        <>
          <strong>
            {saved ? '复核本项目记住的拆分规则' : '根据本轮 ' + examples.length + ' 条单独调整归纳'}
          </strong>
          <AttemptPreview
            key={snapshot}
            snapshot={snapshot}
            path={path}
            sent={sent.current}
            context={context}
            onApply={onApply}
            remembered={rule}
            onRemember={rememberable ? store : null}
          />
        </>
      )}
      {status && <p role="status">{status}</p>}
      {rule && (
        <button type="button" className="text-button" onClick={() => store(null)}>
          忘记本项目规则
        </button>
      )}
    </section>
  )
}

/** @param {Props} props */
export default function PreferenceCoach(props) {
  const storageKey = projectKey(props.actor, props.root)
  return (
    <ScopedCoach
      key={JSON.stringify([storageKey, props.path, props.base.job_id])}
      storageKey={storageKey}
      {...props}
    />
  )
}

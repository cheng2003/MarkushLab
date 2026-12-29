import OwnershipChange from './OwnershipChange'
import {rowLabels,swapTerms} from './drawingStatus'
import React, { useEffect, useState } from 'react'
import { api, issueName } from '../../../services/api'
import { preselected } from './CutComparison'
import Fragment from '../review/AssignmentFragment'
import { ActionStatus, Field, Mol } from '../../../components/WorkbenchUi'

const status = {automatic:'自动匹配',selected:'按选择采用',undecided:'拆分方式待选',protected:'受保护',ownership:rowLabels.ownership,
  excluded:'本图排除',held:'暂不采用',undo:'撤回拆分示例',invalid:'导入异常',unmatched:'暂未匹配'}

// Keep exceptions distinct, including their reasons and original identifiers.
function MatchBreakdown({rows,unspecified,preserved}) {
  const groups=new Map()
  for(const row of rows){
    const label=[status[row.status]||row.status,row.retained.length?'沿用 '+row.retained.join('、'):'',
      unspecified.has(row.id)?'未指定构型':'',preserved.has(row.id)?'保留原构型':'',
      row.review?'核验有疑点':'',row.reason?.split('、').map(k=>issueName[k]||k).join('、')].filter(Boolean).join(' · ')
    if(!groups.has(label))groups.set(label,{ids:[],normal:['automatic','selected'].includes(row.status)&&!row.review&&!row.reason&&!unspecified.has(row.id)})
    groups.get(label).ids.push(row.id||'第 '+row.line+' 行')
  }
  return <div className="drawing-breakdown">
    {Array.from(groups).sort((a,b)=>Number(a[1].normal)-Number(b[1].normal)).map(([label,{ids,normal}])=>
      <p key={label}><strong className={normal?'':'drawing-risk'}>{label}（{ids.length}）</strong>{ids.join('、')}</p>)}
  </div>
}

export function FormulaImpact({view}){
  if(!view?.before.count)return null
  const {before,groups}=view
  const changed=groups.length!==before.count
  const statements=[]
  if(changed)statements.push('保存后由 '+before.count+' 式变为 '+groups.length+' 式')
  for(const [index,g] of groups.entries()){
    const prefix=groups.length>1?'第 '+(index+1)+' 式 · ':''
    const info=[]
    if(changed)info.push((g.adopted===0?'沿用原式 ':g.adopted===g.count?'本次采用 ':'共 ')+g.count+' 条')
    if(before.count===1&&g.adopted){
      const removed=before.labels.filter(k=>!g.labels.includes(k))
      if(removed.length)info.push('不再使用 '+removed.join('、'))
      for(const k of g.labels.filter(k=>!before.labels.includes(k))){
        const actual=g.observed[k]
        const allowed=g.choices[k]
        info.push('新增 '+k+(g.hydrogen.includes(k)?'，本式均为 H':actual?.length?
          '，允许 '+allowed.join('、')+'，本式实际为 '+actual.join('、'):''))
      }
    }
    if(changed&&!g.adopted){
      const kept=g.labels.filter(k=>groups.some(other=>other.adopted&&!other.labels.includes(k)))
      if(kept.length)info.push('保留 '+kept.join('、'))
    }
    if(info.length)statements.push(prefix+info.join('，'))
  }
  if(!statements.length)return null
  return <div className="drawing-impact" aria-label="通式变化">
    {statements.map((s,i)=>i?<div key={i}>{s}</div>:<strong key={i}>{s}</strong>)}
  </div>
}

const checkNames = {
  inputs: '输入', variables: '变量', reconstruction: '逐号还原',
  assignments: '归属', fragments: '片段', scope: '正文范围',
}

function ScopeCheck({ plan }) {
  const failed = Object.entries(plan.checks || {}).filter(([, passed]) => !passed)
  if (plan.scope_complete && plan.checks?.scope) return <span>范围已核完 · 通过</span>
  return (
    <details>
      <summary className="drawing-risk">{plan.scope_complete ? '范围已核完 · 有差异' : '范围未核完'}</summary>
      <p>未通过项 · {failed.map(([key]) => checkNames[key] || key).join('、') || '正文范围'}</p>
      {plan.scope_complete ? (
        <p>{plan.extra_count ? '发现清单外结构 ' + plan.extra_count + ' 个。' : ''}请核对缺失编号、输入异常和组合限定。</p>
      ) : <p>覆盖数只计算已列输入，不能证明全部组合已核完。</p>}
    </details>
  )
}

export function DrawingSummary({summary,saved,plan,heldBack,combined}) {
  if (!summary) return null
  const {applied,total,verified,retained} = summary
  const held=new Set(heldBack)
  const rows=summary.rows.map(row=>row.status==='undecided'&&held.has(row.id)
    ? {...row,status:'held'}:row.status==='unmatched'&&row.code==='ownership_pending'?{...row,status:'ownership'}:row)
  const unspecified = new Set(summary.unspecified_stereo_ids || [])
  const preserved = new Set(summary.retained_chirality_ids || [])
  const flagged=rows.filter(r=>r.review || unspecified.has(r.id)).length
  const counts=new Map()
  const retainedUnmatched=rows.filter(r=>r.status==='unmatched'&&r.retained.length).length
  const otherRetained=retained-retainedUnmatched
  if(plan)for(const row of rows){
    if(!['automatic','selected'].includes(row.status))counts.set(row.status,(counts.get(row.status)||0)+1)
  }
  return <>
    {!!summary.fragment_picks?.length&&<p>按完整片段选择 {summary.fragment_picks.length} 种，涉及 {new Set(summary.fragment_picks.flatMap(p=>p.ids)).size} 条分子。</p>}
    {plan&&<FormulaImpact view={plan.formula_view}/>}
    {!!summary.retained_chirality&&<p className="ws-scope-note">通式未限定的手性已按原分子保留，共 {summary.retained_chirality} 条{summary.retained_chirality_ids&&' · '+summary.retained_chirality_ids.join('、')}</p>}
    {!!summary.unspecified_stereo_ids?.length&&<p className="drawing-risk">输入未指定构型 {summary.unspecified_stereo_ids.length} 条 · {summary.unspecified_stereo_ids.join('、')}。请核对原表。保存后，只有不含其他问题的编号可单独跳过构型提醒。</p>}
    {!!summary.position_groups?.length&&<details className="drawing-summary">
      <summary>实际连接位置 · 按 {summary.position_groups.length} 张具体图保存</summary>
      {summary.position_groups.map(g=><div key={g.name} className="attachment-summary">
        <Mol compact monochrome smiles={g.core} xSites={g.x_sites} alt={g.name}/>
        <div><strong>{g.name} · 主图位置 {g.landing.join('、')}</strong><p>{g.ids.join('、')}</p></div>
      </div>)}
    </details>}
    {plan&&<div className="drawing-metrics" aria-label="本次核验">
      <span>本图拟采用 <b>{applied} / {total}</b></span>
      <span>整稿还原 <b>{verified} / {total}</b></span>
      <span>系统正文覆盖 <b>{plan.scope_covered??'—'} / {total}</b></span>
      <ScopeCheck plan={plan}/>
    </div>}
    {plan&&(retained>0||total-applied-retained>0||counts.get('undecided')>0||flagged>0)&&<div className="drawing-disposition"  aria-label="本次去向">
      {retained>0&&<span>原稿沿用 {retained} 条</span>}
      {total-applied-retained>0&&<span>未采用 {total-applied-retained} 条</span>}
      {counts.get('undecided')>0&&<span>待选 {counts.get('undecided')} 条</span>}
      {flagged>0&&<span>有疑点待核 {flagged} 条</span>}
      {!!(counts.get('undecided')||flagged)&&<small>待选、待核对可能与前面的编号重合，详见匹配明细。</small>}
    </div>}
    {plan&&plan.scope_covered>verified&&<span className="v2-warn">正文覆盖数多出 {plan.scope_covered-verified} 条，仍需验证还原。</span>}
    {summary.ownership_changes?.map(change=><OwnershipChange key={change.id} id={change.id} change={change}/>)}
    {!!summary.cut_changes?.length&&<details className="drawing-summary">
      <summary>与常规自动切口不同的 {summary.cut_changes.length} 条</summary>
      {summary.cut_changes.map(row=><p key={row.id}><strong>编号 {row.id}</strong><br/>
        常规切口　{row.before}<br/>本次选择　{row.after}</p>)}
    </details>}
    <details className="drawing-summary">
      <summary>
        {combined?'整稿还原 '+verified+' / '+total+' · 查看明细':plan?'匹配明细':<>{saved?'本图采用':'本图拟采用'} {applied} / {total}{!saved&&<> · 整稿还原 {verified} / {total}</>}</>}
        {Array.from(counts,([key,n])=><span key={key} className="drawing-risk"> · {status[key]||key} {n} 条
          {key==='unmatched'&&retainedUnmatched>0&&(retainedUnmatched===n?'，均沿用原式':'，其中 '+retainedUnmatched+' 条沿用原式')}</span>)}
        {!combined&&!plan&&retainedUnmatched>0&&' · 未匹配中 '+retainedUnmatched+' 条沿用原式'}
        {otherRetained>0&&' · '+(retainedUnmatched?'另有 ':'')+otherRetained+' 条沿用原式'}
        {flagged>0&&<strong className="drawing-risk"> · {flagged} 条核验有疑点</strong>}
      </summary>
      {saved&&<p>保存时可还原原分子 {verified} / {total}</p>}
      {!!summary.manual_ids?.length&&<p><strong>本次人工确认（{summary.manual_ids.length} 条）</strong> {summary.manual_ids.join('、')}</p>}
      {summary.batch_sources&&Array.from(new Set(Object.values(summary.batch_sources)),title=>{
        const ids=Object.keys(summary.batch_sources).filter(id=>summary.batch_sources[id]===title)
        return <p key={title}><strong>{title}（{ids.length} 条）</strong> {ids.join('、')}</p>
      })}
      <MatchBreakdown rows={rows} unspecified={unspecified} preserved={preserved}/>
    </details>
  </>
}

function mostDistinct(ids,options) {
  let example = ids[0], count = 0
  for (const id of ids) {
    const values = new Set(options.map(option=>option.get(id)))
    if (!values.has(undefined)&&values.size>count) {
      example = id
      count = values.size
      if (count===options.length) break
    }
  }
  return {example,count}
}

export function PositionChoices({positions,position,onChange,matching,individual,available,demonstrations,prominent}) {
  const menu = positions.map(p=>({...p,options:new Map(Object.entries(p.options_by_id)),ids:matching(p)}))
  const examples = [...individual].filter(([id,value])=>value&&available(id))
  for (const item of menu) {
    item.conflicts = examples.filter(([id,o])=>item.options.has(id)&&item.options.get(id)!==o).length
    item.unknown = examples.filter(([id])=>!item.options.has(id)).length
  }
  // Keep per-position comparisons factual. Only an explicit example may
  // narrow the recommendation or determine which alternatives to compare.
  const aligned = menu.filter(p=>demonstrations.every(([id,option])=>p.options.get(id)===option))
  const candidate = aligned.length===1&&aligned[0]
  const {example,count} = mostDistinct(aligned[0]?.ids||[],aligned.map(p=>p.options))
  return <>
    {prominent?<section aria-label="批量设置切分位置">
      <div className="drawing-position-heading">
        <strong>批量处理 · 选择切分位置</strong>
        {position?<button type="button" className="text-button" onClick={()=>onChange('')}>取消批量选择</button>
          :<span>也可在下方逐类核对</span>}
      </div>
      {position&&<p>本轮位置批选编号 {menu.find(p=>p.id===position)?.ids.join('、')||'无'}。撤销的片段不会自动补入。</p>}
      <div className="drawing-position-options">
        {menu.map(p=>{
          const parts=/^(.+?)（(.+)）$/.exec(p.title)
          const selected=p.id===position
          return <button type="button" key={p.id} aria-pressed={selected}
            disabled={!p.ids.length} onClick={()=>onChange(p.id)}>
            <strong>{parts?.[1]||p.title}</strong>
            <span>{selected?'已选 ':''}{p.ids.length} 条</span>
            {parts&&<small>{parts[2]}</small>}
            {!!examples.length&&<small>{p.conflicts?p.conflicts+' 条与已选不同':
              p.unknown?p.unknown+' 条无法对照':'与已选相符'}</small>}
          </button>
        })}
      </div>
    </section>:<Field label="批量设置切分位置">
      <select value={position} onChange={e=>onChange(e.target.value)}>
        <option value="">不统一选择，逐类核对</option>
        {menu.map(p=><option key={p.id} value={p.id}>{p.title} · {p.ids.length} 条
          {examples.length>0&&(p.conflicts?' · '+p.conflicts+' 条与已选不同'
            :p.unknown?' · '+p.unknown+' 条无法对照':' · 与已选相符')}</option>)}
      </select>
    </Field>}
    {(!prominent||individual.size>0||!menu.some(p=>p.ids.length))&&
      <p>{menu.some(p=>p.ids.length)?'只填入未选编号，保留上次的拆分示例、单独调整和例外。':'没有可统一填入的编号，可逐类调整。'}</p>}
    <details className="preview-position-list">
      <summary>核对各位置的适用编号及短段</summary>
      {menu.map(p=><p key={p.id}><strong>{p.title} · {p.ids.length} 条</strong>　{p.ids.join('、')||'没有可填的编号'}</p>)}
      <small>按位置只处理可用编号，保留单独选择、其他批选及待联选的片段。切换位置会更新本次位置批选。</small>
    </details>
    {!!demonstrations.length&&<p>{candidate
      ? '只有“'+candidate.title+'”与本轮示范的 '+demonstrations.length+' 条均相符。请核对是否沿用。'
      : aligned.length?'有 '+aligned.length+' 种位置与本轮示范的 '+demonstrations.length+' 条均相符。'
      :'暂无一种位置能解释全部示范。'}</p>}
    {count>1&&(!prominent||!position)&&<p>编号 {example} 在{demonstrations.length?'相符的':'这些'}位置方案中有 {count} 种不同拆分方式，可优先对照。</p>}
  </>
}

export function ComparedFragments({context,plans,selected,choose}) {
  const {labels,families,records} = context
  const [sample,setSample] = useState('')
  const ids = plans[0]?.proposal.picks.flatMap(p=>p.ids) || []
  const options = plans.map(plan=>new Map(plan.proposal.picks.flatMap(p=>p.ids.map(k=>[k,p.option]))))
  const {example,count} = mostDistinct(ids,options)
  const id = ids.includes(sample) ? sample : example
  if (!id) return null
  const family = families.find(f=>f.ids.includes(id))
  if (!family) return null
  return <section className={'drawing-family-body'+(choose?'':' drawing-proof')} aria-label={choose?'同一分子的分配结果对比':'建议取值核对'}>
    <div className="drawing-sample">
      <Mol compact monochrome smiles={records.get(id)?.key} alt={'对比分子 '+id}/>
      <div>
        <Field label={choose?'对照编号':'核对建议编号'}><select value={id} onChange={e=>setSample(e.target.value)}>
          {ids.map(k=><option key={k}>{k}</option>)}
        </select></Field>
        {choose&&count>1&&id===example&&<p>此编号可对照 {count} 种不同拆分方式。</p>}
          {choose && (
            <p>
              下方对照同一分子在各方案中的取值。
              {context.cutPreview
                ? '查看不会改选，点填入后生效。'
                : '选择方案将同时作用于本次比较的 ' + ids.length + ' 条。'}
            </p>
          )}
      </div>
    </div>
    <div className="drawing-options">
      {plans.map(plan=>{
        const pick = plan.proposal.picks.find(p=>p.ids.includes(id))
          const option =
            pick && family.options.find(/** @param {{key:string}} o */ (o) => o.key === pick.option)
          const parts = option?.assignments[id]
        if (!parts) return null
        const active = choose&&plan.trial===selected
        return <div key={plan.trial||id} className={'drawing-option'+(active?' selected':'')}>
          {choose?<button type="button" className="button secondary small" aria-pressed={active}
            onClick={()=>choose(plan)}>查看方案 {plan.trial} 的分配结果</button>:<strong>第 {pick.family.slice(1)} 类 · 拆分方式 {pick.option.slice(1)}</strong>}
              {context.cutPreview?.(id, pick.option)}
              <div className="drawing-terms">
                {parts.map(
                  /** @param {string} term @param {number} index */ (term, index) => (
                    <Fragment
                      labels={labels}
                      key={index}
                      term={term}
                      rings={context.rings}
                      ring={option.ring_variants?.[id]?.[term]}
                    />
                  ),
                )}
              </div>
        </div>
      })}
    </div>
  </section>
}

export function VerifiedPicks({plan,onPick,children,context}) {
  const entries = plan.picks.map(p=>'第 '+p.family.slice(1)+' 类拆分方式 '+p.option.slice(1)+' · '+p.ids.join('、'))
  return <div className="drawing-verified">
    <div className="drawing-apply">
      <div>
        <p>本机复验 {plan.ids.length} 条 · 可还原原分子 {plan.after} 条 · <span className={plan.extra_count||!plan.scope_complete?'drawing-risk':''}>
          {plan.scope_complete?'额外结构 '+plan.extra_count+' 个'
            :'范围尚未核完，'+(plan.extra_count?'至少 '+plan.extra_count+' 个额外结构':'暂未发现额外结构')}
        </span></p>
        {entries.join('　').length<=90
          ? <div className="drawing-picks">{entries.map(entry=><span key={entry}>{entry}</span>)}</div>
          : <details><summary>查看全部 {plan.ids.length} 条编号和拆分方式</summary>
              {entries.map(entry=><p key={entry}>{entry}</p>)}
            </details>}
      </div>
      <div>
        <button className="button primary small" type="button" onClick={()=>onPick(plan)}>{children}</button>
        <small>填入后仍需保存前检查并确认保存</small>
      </div>
    </div>
    <ComparedFragments context={context} plans={[{proposal:plan}]}/>
  </div>
}

export function useTeaching(path,request) {
  const [result,setResult] = useState(null)
  useEffect(()=>{
    if (!request) return
    const controller = new AbortController()
    const timer = setTimeout(async()=>{
      try {
        const {transfer} = await api(path+'/compare',{method:'POST',body:JSON.parse(request),signal:controller.signal})
        if (!controller.signal.aborted) setResult({request,transfer})
      } catch {
        // Optional local check. Keep all manual controls usable if it fails.
        if (!controller.signal.aborted) setResult(null)
      }
    },350)
    return ()=>{ clearTimeout(timer); controller.abort() }
  },[path,request])
  return request&&result?.request===request ? result.transfer : null
}

// Keep the strongest exact name visible. The full set stays available for inspection.
export function brief(words) {
  const exact = words.filter(w=>w.startsWith('仅'))
  if (exact.length) return exact.find(w=>!['仅碳','仅氮','仅氧','仅硫','仅饱和碳'].includes(w))||exact.at(-1)
  return words.filter(w=>!words.some(other=>other!==w&&other.startsWith(w[0])&&other.endsWith(w.slice(1)))).join('且')
}

export function TeachingAdvice({plan,onPick,anchor,context}) {
  if (!plan) return null
  return <section className="drawing-review" aria-label="核对拆分示例" ref={anchor} tabIndex={-1}>
    <strong>参照 {plan.examples.join('、')} 的拆分方式</strong>
    <p>推测规则为 {Object.entries(plan.conditions).map(([site,words])=>site+' '+brief(words)).join('，')}。请核对是否适用于其他编号。</p>
    {plan.variable_linker&&<p className="field-error">{plan.variable_linker} 的直链亚烷基长度有变化。
      已按其他位置独立复核切口，请确认允许链长变化。</p>}
    <details><summary>查看完整核验条件</summary>
      {Object.entries(plan.conditions).map(([site,words])=><p key={site}>{site} · {words.join('、')}</p>)}
    </details>
    <VerifiedPicks context={context} plan={plan} onPick={onPick}>按示例填入另外 {plan.ids.length} 条</VerifiedPicks>
  </section>
}

export function suggestedCut(advice) {
  if (!advice?.trials) return null
  const candidate = advice.interpretation ? advice.trials.find(t=>t.trial===advice.interpretation.trial) : preselected(advice)
  if (!candidate?.passed||candidate.preference_conflict||!candidate.proposal) return null
  const choice = candidate.proposal
  return {...choice,ids:choice.picks.flatMap(p=>p.ids),after:candidate.after,extra_count:candidate.extras,
    scope_complete:candidate.scope_complete,trial:candidate.trial}
}

function ModelAdvice({advice,single,onPick,context,anchor}) {
  if (!advice) return null
  if (advice.pending) return <p><ActionStatus>{advice.message||'WorkBuddy 正在后台核对，'}可继续编辑或保存。</ActionStatus>
    <button className="text-button" type="button" onClick={advice.stop}>停止等待</button></p>
  const interpreted = advice.interpretation
  const attempts = advice.history?.filter(item=>item.tool==='match'&&item.status==='ok')||[]
  const feedback = attempts.at(-1)
  const revised = attempts.length>1&&attempts[0].conditions&&feedback.conditions
  const combined = advice.combined
  const singleLabel = single&&'确认理解并填入第 '+advice.family.slice(1)+' 类拆分方式 '+single.choice.slice(1)
  const local = single&&!combined&&!interpreted&&advice.model_selected!==single.trial
  const title = local?'本机候选':combined||single?'WorkBuddy 建议':'WorkBuddy 核对结果'
  return <section className="drawing-review drawing-model" aria-label={title} ref={anchor} tabIndex={-1}>
    <strong>{title}</strong>
    {interpreted&&<span> · 模型理解为 {Object.entries(interpreted.conditions).map(([k,v])=>k+' '+v).join('，')}</span>}
    {feedback&&<p>按条件筛查的编号中，{[
      feedback.unique&&feedback.unique+' 条拆分方式唯一',
      feedback.ambiguous&&feedback.ambiguous+' 条有多种拆分方式',
      feedback.unmatched&&feedback.unmatched+' 条没有符合条件的拆分方式',
    ].filter(Boolean).join('，')||'暂无可筛查编号'}。</p>}
    {!combined&&!single&&<p>{advice.note||'无可直接采用的建议，请核对下方候选。'}</p>}
    {local&&advice.note&&<p>{advice.note}</p>}
    {combined&&<VerifiedPicks context={context} plan={combined} onPick={onPick}>
      确认理解并填入 {new Set(combined.picks.map(p=>p.family)).size} 类共 {combined.ids.length} 条
    </VerifiedPicks>}
    {single&&(!combined?<VerifiedPicks context={context} plan={single} onPick={onPick}>{singleLabel}</VerifiedPicks>
      :<details><summary>只填入第 {advice.family.slice(1)} 类（{single.ids.length} 条）</summary>
        <VerifiedPicks context={context} plan={single} onPick={onPick}>{singleLabel}</VerifiedPicks>
      </details>)}
    {(advice.rounds>0||revised||((combined||single)&&!local&&advice.note))&&<details>
      <summary>{revised?'查看追加预览前后的条件':'查看核对过程'}</summary>
      {advice.rounds>0&&<p>已请求 {advice.rounds} 轮</p>}
      {(combined||single)&&!local&&advice.note&&<p>{advice.note}</p>}
      {attempts.filter(item=>item.conditions).map(item=><p key={item.round}>第 {item.round} 轮 · {Object.entries(item.conditions).map(
        ([site,terms])=>site+' '+terms.join('且')).join('，')} · {item.unique} 条拆分方式唯一，{item.ambiguous} 条有歧义，{item.unmatched} 条不匹配</p>)}
    </details>}
  </section>
}

export default function DrawingReview({report,advice,single,anchor,onPick,onScope,context,compact}) {
  if (!report) return null
  const {questions,preflight,attempts,comparisons,alternatives} = report
  const skipped = comparisons.reduce((n,c)=>n+c.skipped,0)
  const reasons = new Map()
  for(const {reason,family,ids} of questions){
    const key=reason||'待确认拆分方式'
    if(!reasons.has(key))reasons.set(key,{families:[],count:0})
    const entry=reasons.get(key)
    entry.families.push(family.slice(1))
    entry.count+=ids.length
  }
  return <>
  <ModelAdvice context={context} advice={advice} single={single} anchor={anchor} onPick={onPick}/>
  <section className="drawing-review" aria-label="自动检查">
    {(skipped>0||questions.length>0)&&<div className={compact?'drawing-review-line':undefined}>
      {skipped>0&&<span className="drawing-risk">{skipped} 个候选未做整稿预览</span>}
      {[...reasons.keys()].some(r=>r.includes('试算上限'))&&<span className="drawing-risk">已到自动试算上限，请人工核对。未完成的是整稿比较，可继续选择已核实的候选。</span>}
      {questions.length>0&&<details><summary>{compact?'查看待选原因':'查看各类待选原因'}</summary>
        {Array.from(reasons,([reason,{families,count}])=>
          <p key={reason}>第 {families.join('、')} 类（{count} 条） · {reason}</p>)}
      </details>}
    </div>}
    {report.drawing_summary&&preflight.extra_count>0&&<p className="ws-scope-note">
      {(preflight.scope_complete?'清单外结构 ':'清单外结构至少 ')+preflight.extra_count+' 个'}
    </p>}
    {preflight.preference_review&&<p className="field-error">偏好待确认 · {preflight.preference_review}</p>}
    {preflight.blocked_reasons?.map((s,i)=><p className="field-error" key={i}>{s}</p>)}
    {!!preflight.risks?.length&&<details><summary>查看 {preflight.risks.length} 项影响</summary>
      {preflight.risks.map((r,i)=><p key={i}>{r}</p>)}</details>}
    {!!alternatives.length&&<div>
      <strong>相同输入的其他写法</strong>
      {alternatives.map(a=><div key={a.key} className="drawing-shared-actions">
        <p>{a.label} · 还原 {a.verified} 条 · 额外结构{a.scope_complete?' ':'至少 '}{a.extra_count} 个</p>
        <button type="button" className="button secondary small" onClick={()=>onScope(a.key)}>保存前检查{a.label}</button>
      </div>)}
      <p>请核对是否允许直连、氢或自由组合。</p>
    </div>}
    {comparisons.length>0&&<details><summary>{compact?'比较还原与覆盖范围':'查看各拆分方式的分子还原情况与覆盖范围'}</summary>
      {attempts>0&&<p>已比较 {attempts} 个方案</p>}
      {comparisons.map(c=><div key={c.family}>
        <b>第 {c.family.slice(1)} 类</b>
        {!c.options.length&&<p>本次没有通过核验的拆分方式。</p>}
        {c.options.map(o=><p key={o.option}>拆分方式 {o.option.slice(1)} · 还原 {o.after} 条 · 额外结构
          {o.scope_complete?' ':'至少 '}{o.extra_count} 个</p>)}
      </div>)}
    </details>}
  </section>
  </>
}

function Overlap({plan,remaining,choice}) {
  if (!plan) return null
  const proposed = new Map(plan.picks.flatMap(p=>p.ids.map(id=>[id,p.option])))
  const common = remaining.filter(id=>proposed.has(id))
  if (!common.length) return null
  const here = remaining.filter(id=>!proposed.has(id))
  const there = plan.ids.filter(id=>!common.includes(id))
  const different = choice && common.filter(id=>choice.picks.some(p=>p.ids.includes(id)&&p.option!==proposed.get(id)))
  return <details>
    <summary>与下方拆分示例建议重合 {common.length} 条 · 仅共同切口 {here.length} 条 · 仅拆分示例 {there.length} 条</summary>
    <p>重合编号 {common.join('、')}。请同时核对各编号的拆分方式。</p>
    {!!different?.length&&<p className="field-error">与参照一致的拆分方式和拆分示例推测有分歧 · {different.join('、')}</p>}
    {!!here.length&&<p>仅共同切口 · {here.join('、')}</p>}
    {!!there.length&&<p>仅拆分示例 · {there.join('、')}</p>}
  </details>
}

export function SharedDecisions({items,families=[],labels,untouched,choices,available,onPick,unchanged,transfer,demonstrations}) {
  if (!items?.length) return null
  return items.map(q=>{
    const remaining = q.ids.filter(untouched)
    if (!remaining.length) return null
    const prior = q.taught.filter(id=>available(id)&&choices.get(id))
    const manual = q.ids.filter(id=>demonstrations.has(id))
    const compatible = q.choices.filter(c=>manual.every(id=>c.picks.some(p=>p.ids.includes(id)&&p.option===demonstrations.get(id))))
    const linked = prior.length===q.taught.length&&q.taught.length>0&&unchanged
    const hint = linked?q.suggested:manual.length>0&&compatible.length===1?compatible[0].key:null
    const conflict = !compatible.length||linked&&q.conflict
    const swap = q.kind==='swap'
    const sample=remaining[0]
    const examples=swap?q.choices.map(c=>swapTerms(c,sample,families)):[]
    const bridge=examples.some(parts=>parts.some(t=>(t.match(/\[(?:\d+)?\*:\d+\]/g)||[]).length>1))
    return <section className="drawing-review" key={q.atom+q.ids[0]} aria-label={swap?'共同位置归属':'共同切口'}>
      <strong>{q.atom}{swap?'统一放在哪个位置？':'归给哪一侧？'}</strong>
      {swap&&<p><strong>代表编号 {sample}</strong> · 两种方案只交换 {q.choices.map(c=>c.label).join(' 和 ')}，其余位置保持不变。请先单独调整例外。</p>}
      <p>涉及 {q.families.length} 类，{remaining.length} 条待选。只填入未决定的行，已选项和例外保持原状。</p>
      {conflict&&<p className="field-error">已有选择不一致，不推断共同偏好。请核对例外。</p>}
      {!conflict&&hint&&<p>{linked?'上次的拆分示例的 '+prior.join('、'):'本轮示范 '+manual.join('、')} 可供参照，仍需确认。</p>}
      {!swap&&<Overlap plan={transfer} remaining={remaining} choice={!conflict&&q.choices.find(c=>c.key===hint)}/>}
      <details><summary>查看待选编号和各类拆分方式</summary>
        {q.choices.map(c=><p key={c.key}>{q.atom}归 {c.label} · {c.picks.map(p=>{
          const ids=p.ids.filter(untouched)
          return ids.length?'第 '+p.family.slice(1)+' 类拆分方式 '+p.option.slice(1)+'（'+ids.join('、')+'）':''
        }).filter(Boolean).join('，')}</p>)}
      </details>
      {!(swap&&conflict)&&<div className="drawing-shared-actions">
        {q.choices.map((c,index)=><div key={c.key}>
          {bridge&&<div className="drawing-terms">
            {examples[index].map((term,i)=><div key={i}>
              <Fragment labels={labels} term={term}/>
            </div>)}
          </div>}
          <button type="button" className="button secondary small" aria-description={swap?'代表编号 '+sample:undefined} onClick={()=>onPick(c)}>
            {q.atom}归 {c.label} · 填入 {remaining.length} 条
          </button>
          {!conflict&&hint===c.key&&<small>与参照一致</small>}
          {unchanged&&<p>可还原原分子 {c.after} 条 · 额外结构{c.scope_complete?' ':'至少 '}{c.extra_count} 个</p>}
        </div>)}
      </div>}
      {swap&&unchanged&&q.choices.some(c=>c.extra_count>0)&&<p className="field-error">有方案会产生清单外结构，填入后请核对范围。</p>}
      {!unchanged&&<p>已有调整，请以重新检查的整稿结果为准。</p>}
    </section>
  })
}

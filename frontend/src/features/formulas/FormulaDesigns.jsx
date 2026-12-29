import React, { useState } from 'react'
import { structureUrl } from '../../services/api'
import {requestFormula} from '../../services/workspaceRequests'
import './FormulaDesigns.css'

function SearchDetails({result}) {
  const trace=result.search
  if (!trace) return null
  const ref=trace.reference||{}
  const rows=[
    ['对齐超时',ref.timeout],['未开始对齐',ref.not_started],['参考匹配数量达到上限',ref.match_limit],
    ['未匹配参考结构',ref.no_match],['需复核位置',trace.position_review],
    ['尚未确认位置',trace.position_incomplete],
  ].filter(([,ids])=>ids?.length)
  const limited=trace.limited
  const steps=trace.merge_steps||[]
  return <details className="design-details">
    <summary>{limited?'部分骨架尚未搜完':'查看搜索详情'}</summary>
    {trace.mode==='rechecked'&&<p>已按当前草稿重新核验已有骨架。</p>}
    {trace.network?.skipped_size&&<p>部分复杂环系尚未搜索。</p>}
    {trace.rescue?.ambiguous&&<p>共同环系可能对应多个位置，请核对取代基位置。</p>}
      {trace.rescue?.stereo_conflict>0&&<p>补查的环系与部分原分子的立体构型冲突，已排除这张画法。</p>}
      {trace.rescue?.incompatible&&<p>补查的骨架无法匹配整批，已排除这张画法。</p>}
      {trace.rescue?.boundary&&<p>补查的骨架需要切开环或多重键，已排除这张画法。</p>}
    {trace.rescue?.timeout&&<p>补查共同环系达到时限，已保留其他画法。</p>}
    {trace.rescue?.size_limit&&<p>部分结构过大，未补查共同环系，仍保留常规候选。</p>}
    {trace.rescue?.calculation_failed&&<p>补查的环系未通过本机计算，未参与推荐。</p>}
    {limited&&<p>可继续搜索其他骨架，或在「从代表分子开始」模式中选择母核。</p>}
    {rows.map(([label,ids])=><details key={label}><summary>{label} · {ids.length} 条</summary><p>{ids.join('、')}</p></details>)}
    {result.alignment?.provisional_ids?.length>0&&result.alignment.status==='consistent'&&<p>{result.alignment.message}</p>}
    {trace.scaffold_timeout&&<p>共同结构搜索达到时限，保留已发现的候选。</p>}
    {trace.merge_limited&&<p>部分系列尚未尝试合并。</p>}
    {trace.topology?.search_limited>0&&<p>环系搜索达到上限 {trace.topology.search_limited} 次。</p>}
    {trace.topology?.calculation_failed>0&&<p>环系计算失败 {trace.topology.calculation_failed} 次，未穷尽候选。</p>}
    {trace.calculation_failed>0&&<p>部分候选在本机核算时出错，未参与推荐。</p>}
    {steps.length>0&&<details><summary>系列合并过程 · {steps.length} 次</summary><ol>
      {steps.map((s,i)=><li key={i}>{s.level&&'第 '+s.level+' 层 · '}原分组 {s.from.map(group=>group.join('、')).join(' 与 ')} 合并，还原 {s.rows} 条。</li>)}
    </ol></details>}
  </details>
}

export function PositionEvidence({stats,records}) {
  const [picked,setPicked]=useState(0)
  const items=stats.projection_examples||[]
  const item=items[picked]||items[0]
  const row=item&&records?.find(r=>r.id===item.id)
  if (!row) return null
  return <details className="design-orientation">
    <summary>比较可能的连接位置</summary>
    <label>核对编号 <select value={String(items.indexOf(item))} onChange={event=>setPicked(Number(event.target.value))}>
      {items.map((e,i)=><option key={e.id} value={i}>{e.id}</option>)}
    </select></label>
    <p>{item.site} 有 {item.count} 种原子对应关系，以下展示其中 {item.projections.length} 种。高亮部分均能还原该分子，请核对切分边界。</p>
    <div>{item.projections.map(({atoms,anchors},i)=><figure key={i}>
      <img loading="lazy" src={structureUrl(row.raw||row.key,atoms.length?atoms:anchors,true)}
        alt={item.id+' 的位置 '+(i+1)}/><figcaption>位置 {i+1}{!atoms.length&&' · 连接端'}</figcaption>
    </figure>)}</div>
  </details>
}

function Summary({stats,records,inlineEvidence=true}) {
  return <>
    <div className="design-facts">可还原 {stats.verified}/{stats.total} · <span className="variable-count">{stats.variables} 个变量</span>
      {stats.group_count>1&&' · '+stats.group_count+' 个分组'}
      {stats.parts>1&&' · '+stats.parts+' 段固定结构'}
      {stats.largest_ring>0&&<span className="ring-size"> · 最大环至少 {stats.largest_ring} 元</span>}
    </div>
    {stats.repeats?.map(({label,lower,upper})=><div key={label} className="design-facts">
      {label} · (CH₂)ₙ，n = {lower} 至 {upper}{lower===0&&'，0 表示直接连接'}
    </div>)}
    {stats.ring_variables?.length>0&&<div className="design-facts">{stats.ring_variables.join('、')} 按实际环系列出</div>}
    {stats.position_patterns?.map((family,i)=><details className="design-pattern" key={i}>
      <summary>同环取代 (R)ₘ · m = {family.counts.join('、')}</summary>
      <p>{family.sites.join('、')} 有相同的非氢取值。下表只统计输入中出现的位置，不推定其他组合也允许。</p>
      {family.masks.map((mask,j)=><div key={j}>{mask.positions.join('、')||'未取代'} · {mask.n} 条 · {mask.ids.join('、')}{mask.n>mask.ids.length&&' 等'}</div>)}
      {family.mask_count>family.masks.length&&<small>共 {family.mask_count} 种位置组合，仅列前 {family.masks.length} 种。</small>}
    </details>)}
    {stats.clean ? (inlineEvidence&&<span className="design-pass">核验通过</span>) :
      <span className="design-risk">{stats.risks.join(' ')}</span>}
    {stats.blocked&&<div className="design-risk">{stats.blocked}</div>}
    {inlineEvidence&&stats.projection_examples?.length>0&&<PositionEvidence stats={stats} records={records}/>}
    {stats.flagged_ids?.length>0&&<details className="design-ids"><summary>需核对 {stats.flagged_ids.length} 条</summary>
      {stats.flagged_ids.join('、')}</details>}
    {stats.stereo_warnings>0&&<div className="design-risk">{stats.stereo_warnings} 条未标明手性或双键构型，已按原样保留。</div>}
  </>
}

export function PrimaryDesign({stats, disabled, onEdit, records}) {
  if (!stats) return null
  return <div className="design-primary"><strong>{stats.title}</strong>
    <Summary stats={stats} records={records} inlineEvidence={false}/>
    {onEdit&&!stats.blocked&&<button className="text-button" type="button" disabled={disabled}
      onClick={()=>onEdit(stats)}>编辑此通式</button>}
  </div>
}

export default function FormulaDesigns({path,job,result,refresh,disabled,model,modelBusy,showPrimary,onPreview,onEdit,onView,records}) {
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [instruction,setInstruction]=useState('')
  const waiting=['queued','running'].includes(job?.status)
  const locked=busy||disabled||waiting
  const options=result?.designs||[]
  const all=showPrimary&&result?.summary&&!result.equivalent
    ? [{id:'primary',summary:result.summary},...options] : options
  const [expandedJob,expandJob]=useState(null)
  const expanded=Boolean(job&&expandedJob===job.id)
  const visible=expanded?all:all.slice(0,showPrimary?4:3)
  const levels=result?.search?.merge_levels||[]
  async function post(refine) {
    if (locked) return
    setBusy(true)
    setError('')
    try {
      await requestFormula(path,refine?'assist':'deep',instruction)
      await refresh()
      if (refine) setInstruction('')
    } catch(e) { setError(e.message) }
    finally { setBusy(false) }
  }
  if (!job&& !showPrimary) return null
  return <div className="design-area" aria-label="更多通式方案">
    <div className="design-tools">
      {all.length>0&&<strong>其他候选 · {all.length}</strong>}
      {all.length>(showPrimary?4:3)&&<button type="button" className="text-button" onClick={()=>expandJob(expanded?null:job.id)}>
        {expanded?'收起候选通式':'查看全部候选通式'}</button>}
      {result&&<SearchDetails result={result}/>}
      {!waiting&&<button type="button" className="text-button" disabled={locked}
        onClick={()=>post(false)}>{busy?'正在提交…':result?.search?.mode==='deep'?'重新搜索通式':'搜索更多通式'}</button>}
      {model&&!waiting&&['done','failed'].includes(job?.status)&&<details className="design-instruction">
        <summary>AI 辅助优化</summary>
        <div>
          <label>希望怎样调整通式？
            <textarea maxLength={300} rows={2} value={instruction} disabled={locked||modelBusy}
              placeholder="例如，保留大环，把环内发生变化的原子设为 X"
              onChange={e=>setInstruction(e.target.value)}/>
          </label>
          <small>将向 WorkBuddy 发送调整要求、最多 24 个去掉编号的代表结构及本地环、变量和分组统计。一次比较最多 3 种画法，最多纠错一次，整批分子均在本机复验。</small>
          <button className="button secondary small" type="button" disabled={locked||modelBusy||!instruction.trim()}
            onClick={()=>post(true)}>{modelBusy?'模型正在分析…':'发送给 WorkBuddy 并生成候选'}</button>
        </div>
      </details>}
    </div>
    {error&&<p className="alert error" role="alert">{error}</p>}
    {levels.length>0&&<div className="design-levels" aria-label="合并层级">
      <strong>原始 {levels[0].before} 组</strong>
      {levels.map(({level,after,design_id,clean})=><React.Fragment key={level}>
        <span aria-hidden="true">→</span>
        <button type="button" className="text-button" disabled={locked} onClick={()=>onPreview(design_id)}
          aria-label={'预览第 '+level+' 层合并，'+after+' 组'}>{after} 组{!clean&&' · 待核对'}</button>
      </React.Fragment>)}
    </div>}
    {visible.length>0&&<div className="design-grid">
      {visible.map(({id,summary:s})=><article className="design-item" key={id} aria-label={s.title}>
        <div className="design-figures">
          {s.cores.map((core,i)=><button key={i} type="button" aria-label={'放大'+s.title+(i+1)}
            onClick={()=>onView({group:{core,x_sites:s.x_sites?.[i]},title:s.title})}>
            <img loading="lazy" src={structureUrl(core,null,true,s.x_sites?.[i]||0)} alt={s.title+'结构图'}/>
          </button>)}
        </div>
        <div><strong>{s.title}</strong><Summary stats={s} records={records}/></div>
        <div className="design-actions">
          <button className="text-button" type="button" disabled={locked} onClick={()=>onPreview(id)}>预览草稿</button>
          {onEdit&&s.group_count===1&&!s.blocked&&!s.observed_only&&<button className="text-button" type="button" disabled={locked}
            onClick={()=>onEdit(s)}>编辑此通式</button>}
        </div>
      </article>)}
    </div>}
  </div>
}

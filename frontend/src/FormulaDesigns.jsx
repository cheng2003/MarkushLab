import React, { useState } from 'react'
import { api, structureUrl } from './api'
import './FormulaDesigns.css'

function SearchDetails({result}) {
  const trace=result.search
  if (!trace||trace.mode==='rechecked') return null
  const ref=trace.reference||{}
  const rows=[
    ['对齐超时',ref.timeout],['未开始对齐',ref.not_started],['参考匹配数量达到上限',ref.match_limit],
    ['未匹配参考结构',ref.no_match],['需复核位置',trace.position_review],
    ['尚未确认位置',trace.position_incomplete],
  ].filter(([,ids])=>ids?.length)
  const limited=trace.limited
  const steps=trace.merge_steps||[]
  return <details className="design-details">
    <summary>{trace.mode==='deep'?'深度分析':'快速分析'} · {limited?'部分搜索受限':'查看过程'}</summary>
    <p>本机用时 {((trace.elapsed_ms||0)/1000).toFixed(1)} 秒，比较 {trace.attempted||0} 个模板，
      {trace.exact_candidates||0} 个不同骨架通过整批回拼。{trace.reused_rows>0&&'复用同版已完成的位置对齐 '+trace.reused_rows+' 条。'}</p>
    {limited&&<p>部分尝试未完成，仍可能有其他共同骨架。可继续深度分析，或从代表分子指定母核。已核验的方案可以单独查看。</p>}
    {rows.map(([label,ids])=><details key={label}><summary>{label} · {ids.length} 条</summary><p>{ids.join('、')}</p></details>)}
    {result.alignment?.provisional_ids?.length>0&&result.alignment.status==='consistent'&&<p>{result.alignment.message}</p>}
    {trace.scaffold_timeout&&<p>共同结构搜索达到时限，保留已发现的候选。</p>}
    {trace.deadline&&<p>到达本轮模板比较时限。</p>}
    {trace.truncated>0&&<p>{trace.truncated} 个模板未进入本轮比较。</p>}
    {trace.shortlist_skipped>0&&<p>另有 {trace.shortlist_skipped} 个候选未进入成文复核。</p>}
    {trace.merge_limited&&<p>部分系列尚未尝试合并。</p>}
    {trace.calculation_failed>0&&<p>部分候选在本机核算时出错，未参与推荐。</p>}
    {Object.keys(trace.topology||{}).length>0&&<p>环系与连接分析中，
      {Object.entries(trace.topology).map(([key,value])=>({
        timeout:'达到时限',match_limit:'匹配数受限',site_limit:'变量数受限',atom_limit:'原子数受限',
        search_limited:'试算受限',ambiguous_assignment:'存在多种归属',calculation_failed:'未通过计算',
      }[key]||'未完成')+' '+value+' 次').join('、')}。</p>}
    {!!trace.rejections&&<details><summary>未采用的模板</summary>
      {Object.entries(trace.rejections).map(([key,count])=><p key={key}>
        {{no_match:'未匹配',timeout:'超时',match_limit:'匹配数受限',invalid_boundary:'无法在此处切分',
          layout_rejected:'未能统一连接位置'}[key]||'未通过'} {count} 个
        {trace.first_failure?.[key]?.length>0&&'，各模板首次失败涉及 '+trace.first_failure[key].join('、')}
      </p>)}
    </details>}
    {steps.length>0&&<details><summary>系列合并过程 · {steps.length} 次</summary><ol>
      {steps.map((s,i)=><li key={i}>原分组 {s.from.map(group=>group.join('、')).join(' 与 ')} 合并，回拼 {s.rows} 条。</li>)}
    </ol></details>}
  </details>
}

function Summary({stats}) {
  return <>
    <div className="design-facts">回拼 {stats.verified}/{stats.total}（{Math.round(stats.verified*100/stats.total)}%）
      · 未覆盖 {stats.total-stats.verified} · 变量 {stats.variables}</div>
    <div className="design-facts">
      {stats.group_count>1 ? stats.group_count+' 个分组' : stats.parts>1 ? '分为 '+stats.parts+' 段固定结构' : '固定部分连成一体'}
      {stats.largest_ring>0&&' · 最大环至少 '+stats.largest_ring+' 元'}
      {stats.max_fragment>0&&' · 最大片段 '+stats.max_fragment+' 个重原子'}
    </div>
    <span className={stats.clean?'design-pass':'design-risk'}>{stats.clean?(stats.reason||'位置与成文核验通过'):stats.risks.join(' ')}</span>
    {stats.flagged_ids?.length>0&&<details className="design-ids"><summary>需核对 {stats.flagged_ids.length} 条</summary>
      {stats.flagged_ids.join('、')}</details>}
    {stats.stereo_warnings>0&&<div className="design-risk">{stats.stereo_warnings} 条按输入保留未指定的立体信息。</div>}
  </>
}

export function PrimaryDesign({stats, disabled, onEdit}) {
  if (!stats) return null
  return <div className="design-primary"><strong>{stats.title}</strong>
    <Summary stats={stats}/>
    {onEdit&&<button className="text-button" type="button" disabled={disabled}
      onClick={()=>onEdit(stats)}>在图上调整</button>}
  </div>
}

export default function FormulaDesigns({path,job,result,refresh,disabled,model,modelBusy,showPrimary,onPreview,onEdit,onView}) {
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [instruction,setInstruction]=useState('')
  const waiting=['queued','running'].includes(job?.status)
  const locked=busy||disabled||waiting
  const options=result?.designs||[]
  const visible=showPrimary&&result?.summary&&!result.equivalent
    ? [{id:'primary',summary:result.summary},...options] : options
  async function post(refine) {
    if (locked) return
    setBusy(true)
    setError('')
    try {
      if (refine) await api(path+'/assist',{method:'POST',body:{confirmed:true,instruction:instruction.trim()}})
      else await api(path+'?deep=true',{method:'POST'})
      await refresh()
      if (refine) setInstruction('')
    } catch(e) { setError(e.message) }
    finally { setBusy(false) }
  }
  if (!job&& !showPrimary) return null
  return <div className="design-area" aria-label="更多通式方案">
    <div className="design-tools">
      {visible.length>0&&<strong>其他候选 · {visible.length}</strong>}
      {result&&<SearchDetails result={result}/>}
      {!waiting&&<button type="button" className="text-button" disabled={locked}
        onClick={()=>post(false)}>{busy?'正在提交…':result?.search?.mode==='deep'?'再次深度分析':'深度分析'}</button>}
      {model&&!waiting&&['done','failed'].includes(job?.status)&&<details className="design-instruction">
        <summary>让 WorkBuddy 调整</summary>
        <div>
          <label>希望怎样调整通式？
            <textarea maxLength={300} rows={2} value={instruction} disabled={locked||modelBusy}
              placeholder="例如，保留大环，把环内发生变化的原子设为 X"
              onChange={e=>setInstruction(e.target.value)}/>
          </label>
          <small>将向 WorkBuddy 发送调整要求和最多 24 个去掉编号的代表结构。若本机核验失败，最多反馈一次纠错。整批分子均在本机复验。</small>
          <button className="button secondary small" type="button" disabled={locked||modelBusy||!instruction.trim()}
            onClick={()=>post(true)}>{modelBusy?'模型正在分析…':'确认发送并试算'}</button>
        </div>
      </details>}
    </div>
    {error&&<p className="alert error" role="alert">{error}</p>}
    {visible.length>0&&<div className="design-grid">
      {visible.map(({id,summary:s})=><article className="design-item" key={id} aria-label={s.title}>
        <div className="design-figures">
          {s.cores.map((core,i)=><button key={i} type="button" aria-label={'放大'+s.title+(i+1)}
            onClick={()=>onView({group:{core,x_sites:s.x_sites?.[i]},title:s.title})}>
            <img loading="lazy" src={structureUrl(core,null,true,s.x_sites?.[i]||0)} alt={s.title+'结构图'}/>
          </button>)}
        </div>
        <div><strong>{s.title}</strong><Summary stats={s}/></div>
        <div className="design-actions">
          <button className="text-button" type="button" disabled={locked} onClick={()=>onPreview(id)}>预览草稿</button>
          {onEdit&&s.group_count===1&&<button className="text-button" type="button" disabled={locked}
            onClick={()=>onEdit(s)}>在图上调整</button>}
        </div>
      </article>)}
    </div>}
  </div>
}

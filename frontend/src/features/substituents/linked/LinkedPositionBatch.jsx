import React, { useEffect, useState } from 'react'
import { api } from '../../../services/api'
import { Busy, Field, Mol } from '../../../components/WorkbenchUi'
import ComparisonControls, { useCutComparison } from '../drawing/CutComparison'
import { prepareAI, prepareOnIntent, usePreviewRequest } from '../../../services/aiPreview'
import { isHydrogenSmiles } from './LinkedRSites'
import { ChainClassPreview, LinkedRReusePreview, LinkedRepairPreview } from './LinkedCutPreview'

function PositionComparison({path, name, assignments, instruction, available, labels, busy, onBusy, onApply}) {
  const [error,setError]=useState('')
  const {comparison,trial,chooseTrial,compare}=useCutComparison({
    path,body:{group:name,assignments,excluded_ids:[]},instruction,onBusy,onError:setError,
  })
  const proposal=trial?.proposal
  return <>
    <ComparisonControls {...{available,busy,comparison}} onCompare={compare}
      selectedTrial={trial?.trial} chooseTrial={chooseTrial}/>
    {error&&<p className="field-error" role="alert">{error}</p>}
    {proposal&&<div className="linked-r-batch-report">
      <LinkedRepairPreview preview={proposal.repair_preview}/>
      {proposal.classes.map(item=><ChainClassPreview key={item.ids[0]} {...{item,labels}}/>)}
      <button type="button" className="button secondary small" disabled={busy||!proposal.repair_preview.can_apply}
        onClick={()=>onApply(proposal.assignments,Object.keys(proposal.assignments))}>
        填入本次比较的 {Object.keys(proposal.assignments).length} 条分配结果
      </button>
    </div>}
  </>
}

export function LinkedRBatch({path, name, assignments, canReset, saving, busy, mode, onApply, onReplaceAll, onReset, onBusy}) {
  const [catalog,setCatalog]=useState(null)
  const [selectedStrategy,setSelectedStrategy]=useState('')
  const [selected,setSelected]=useState('')
  const [instruction,setInstruction]=useState('')
  const [report,setReport]=useState(null)
  const [reviewOpen,setReviewOpen]=useState(false)
  const [reviewMessage,setReviewMessage]=useState('')
  const [exceptionAdvice,setExceptionAdvice]=useState(null)
  const [includeRepairStructures,setIncludeRepairStructures]=useState(false)
  const [reuse,setReuse]=useState(null)
  const [error,setError]=useState('')
  const assignmentsKey=JSON.stringify(assignments)
  const runPreview=usePreviewRequest(onBusy,setError)

  useEffect(()=>{
    let active=true
    api(path,{method:'POST',body:{group:name,assignments}})
      .then(result=>{
        if (!active) return
        setCatalog(result)
        if (result.ai_available&&result.unit_stats?.multi_unit) prepareAI('standard')
        setSelectedStrategy(prev=>result.position_strategies?.some(s=>s.id===prev) ? prev : (result.position_strategies?.[0]?.id || ''))
        setSelected(prev=>result.options.some(opt=>opt.retained_fragment===prev) ? prev : '')
      })
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,name,assignmentsKey])

  const strategies=catalog?.position_strategies || []
  const activeStrategy=strategies.find(s=>s.id===selectedStrategy) || strategies[0]
  const choice=catalog?.options.find(option=>option.retained_fragment===selected) || catalog?.options[0]

  async function applyPosition() {
    if (!activeStrategy) return
    onBusy('本机正在按位置拆分并还原…');setError('');setReviewMessage('');setExceptionAdvice(null)
    setReuse(null)
    try {
      const needRemerge=(catalog?.remaining ?? 0)===0
      const result=await api(path,{method:'POST',body:{
        group:name, strategy:activeStrategy.id, assignments, remerge:needRemerge,
      }})
      onApply(result.assignments)
      const appliedCount=Object.keys(result.assignments || {}).length
      setReport({
        kind:'position',
        applied:appliedCount,
        pendingGroups:result.pending_groups,
        stats:result.stats,
        title:activeStrategy.title,
      })
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  async function applyReviewCut(reviewGroup, cut) {
    onBusy('本机正在核对所选切口…');setError('');setReviewMessage('');setExceptionAdvice(null)
    setReuse(null)
    try {
      const selectedAssignments=Object.fromEntries(reviewGroup.ids.map(id=>[id, assignments[id]]))
      const result=await api(path,{method:'POST',body:{
        group:name, assignments:selectedAssignments, remerge:true, review_cut:[cut.near, cut.far],
      }})
      const count=Object.keys(result.assignments).length
      onApply(result.assignments)
      setReport(current=>({...current, pendingGroups:[
        ...(current?.pendingGroups ?? catalog.pending_groups ?? []).filter(item=>item!==reviewGroup),
        ...result.pending_groups,
      ]}))
      setReviewMessage(`本组 ${count} / ${reviewGroup.ids.length} 条通过结构还原检查。`)
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  async function suggestRingHydrogen() {
    setReviewMessage('');setExceptionAdvice(null)
    setReuse(null)
    setIncludeRepairStructures(false)
    const subset = Object.fromEntries(ringReviewGroups.flatMap(item=>item.ids.map(id=>[id,assignments[id]])))
    const otherRows = Object.entries(assignments).filter(([id])=>!Object.hasOwn(subset,id))
    await runPreview('正在请求 WorkBuddy 的环上位点建议…',path,{
      group:name, assignments:subset, ai_assign:true, review_exceptions:true,
      ...(otherRows.length?{local_assignments:Object.fromEntries(otherRows)}:{}),
      include_repair_structures:includeRepairStructures, instruction:instruction.trim(),
    },result=>{
      if (result.recommendations.length||result.repair_preview) setExceptionAdvice(result)
      else setReviewMessage(result.skipped_groups
        ? `${result.skipped_groups} 组超出模型输入上限，原片段已保留。`
        : '暂无可核对的 AI 建议。可继续手动选择环上位置。')
    })
  }

  async function previewRingReuse(item, cut, source) {
    onBusy('本机正在核对同类分子…');setError('');setReuse(null)
    try {
      const subset = Object.fromEntries(ringReviewGroups.flatMap(group=>group.ids.map(id=>[id,assignments[id]])))
      const result = await api(path,{method:'POST',body:{
        group:name, assignments:subset, review_cut:cut, reference_id:item.ids[0],
      }})
      setReuse({source,id:item.ids[0],cut:JSON.stringify(cut),result})
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  function applyRingAssignments(accepted, fromAdvice=false) {
    const count = onApply(accepted,fromAdvice?Object.keys(accepted||{}):[])
    const pendingGroups = reviewGroups
      .map(group=>({...group,ids:group.ids.filter(id=>!Object.hasOwn(accepted,id))}))
      .filter(group=>group.ids.length)
    setReport(current=>({...current,pendingGroups}))
    setExceptionAdvice(current=>{
      const remaining = current?.recommendations.filter(group=>!group.ids.some(id=>Object.hasOwn(accepted,id)))
      return remaining?.length ? {...current,recommendations:remaining} : null
    })
    setReuse(null)
    setReviewMessage(`已填写 ${count} 条通过还原的取值，保存后更新草稿。`)
  }

  async function applyAi() {
    setReviewMessage('');setExceptionAdvice(null)
    setReuse(null)
    await runPreview(catalog.ai_available?'AI 正在分配取代基并核对原分子…':'本机正在分配片段并还原…',path,{
      group:name, ai_assign:true, instruction:instruction.trim(), assignments, remerge:(catalog?.remaining ?? 0)===0,
    },result=>{
      onApply(result.assignments)
      const appliedCount=Object.keys(result.assignments || {}).length
      setReport({
        kind:'ai',
        applied:appliedCount,
        pending:result.pending || [],
        stats:result.stats,
        summary:result.summary,
        aiSource:result.ai_source,
      })
    })
  }

  async function applyExact() {
    if (!choice) return
    onBusy('本机正在按所选拆法还原…');setError('');setExceptionAdvice(null)
    try {
      const result=await api(path,{method:'POST',body:{group:name,retained_fragment:choice.retained_fragment,assignments}})
      const applied=onApply(result.assignments)
      setReport({kind:'exact', applied, pending:result.pending, preserved:result.preserved+Object.keys(result.assignments).length-applied})
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  async function rechoose() {
    onBusy('本机正在重新分析切分位置…');setError('');setReport(null);setReviewMessage('');setExceptionAdvice(null)
    setReuse(null)
    try {
      const result=await api(path,{method:'POST',body:{group:name,assignments,remerge:true}})
      if (result.merged_assignments) onReplaceAll(result.merged_assignments)
      setCatalog(result)
      setSelected('')
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  function reset() {
    setReport(null);setReviewMessage('');setExceptionAdvice(null);setReuse(null);onReset()
  }

  if (!catalog) return error?<p className="field-error" role="alert">{error}</p>:<Busy>正在按化学键分析各分子基团分段…</Busy>
  const total=catalog.total ?? (catalog.preserved + (choice?.matching || 0))
  const remaining=catalog.remaining ?? Math.max(0, total - catalog.preserved)
  const nearDisplay=catalog.near_label || catalog.near_site
  const farDisplay=catalog.far_label || catalog.far_site
  const unitStats=catalog.unit_stats || {two_unit:0, multi_unit:0, single_unit:0}
  const reviewGroups=report?.pendingGroups ?? catalog.pending_groups ?? []
  const ringReviewGroups=reviewGroups.filter(item=>item.cuts.some(cut=>cut.kind==='ring_hydrogen'))
  const labels={[catalog.near_site]:nearDisplay,[catalog.far_site]:farDisplay}
  const reviewCount=reviewGroups.reduce((count, item)=>count+item.ids.length, 0)
  const ringPreview = (item,cut,source)=>ringReviewGroups.length>1&&<>
    <button type="button" className="button secondary small"
      disabled={saving||busy||(source==='advice'&&exceptionAdvice?.repair_preview?.can_apply===false)}
      onClick={()=>previewRingReuse(item,cut,source)}>预览同类分子</button>
    {reuse?.source===source&&reuse.id===item.ids[0]&&reuse.cut===JSON.stringify(cut)&&
      <LinkedRReusePreview result={reuse.result} labels={labels}
        disabled={saving||busy||(source==='advice'&&(exceptionAdvice?.repair_preview?.can_apply===false||reuse.result.repair_preview?.can_apply===false))}
        onApply={()=>applyRingAssignments(reuse.result.assignments,source==='advice')}/>}
  </>

  if (mode === 'position') {
    return <section className="linked-r-batch" aria-label="按位置拆分">
      <div className="linked-r-progress-bar">
        <span>
          已拆完 <strong>{catalog.preserved} / {total}</strong> 条
          {(unitStats.two_unit>0 || unitStats.multi_unit>0) &&
            <small className="muted">（含 {unitStats.two_unit} 条 2 段片段、{unitStats.multi_unit} 条 3+ 段片段）</small>}
        </span>
        <div className="linked-r-site-actions">
          {canReset&&<button type="button" className="text-button" disabled={saving||busy} onClick={reset}>恢复打开前状态</button>}
        </div>
      </div>

      {strategies.length === 0 ? <p className="muted">当前原片段无法按化学键位置自动分段，可切到「按相同片段拆分」或「单独调整拆分方式」。</p> : <>
        <p className="muted">
          按分子结构位置切分，<strong>同一位置允许不同环系或不同连接基</strong>，系统会自动汇总该位置的全部取值范围（无需逐条画图）。
        </p>
        <div className="position-strategy-list" role="radiogroup" aria-label="按位置切分方案">
          {strategies.map(strat=>{
            const active = strat.id === activeStrategy?.id
            return <button type="button" key={strat.id} role="radio" aria-checked={active}
              className={'position-strategy-card'+(active?' selected':'')} disabled={saving||busy}
              onClick={()=>setSelectedStrategy(strat.id)}>
              <div className="position-strategy-head">
                <strong>{strat.title}</strong>
                <span className="chip">覆盖 {strat.matching} / {total} 条</span>
              </div>
              <small className="muted">{strat.description}</small>
              <div className="position-strategy-counts">
                <span>{nearDisplay} 汇总 <strong>{strat.unique_near_count}</strong> 种不同基团</span>
                <span>{farDisplay} 汇总 <strong>{strat.unique_far_count}</strong> 种不同基团</span>
              </div>
            </button>
          })}
        </div>

        <div className="position-apply-row">
          <button type="button" className="button primary small" disabled={saving||busy||!activeStrategy} onClick={applyPosition}>
            {`按此位置一键拆分 ${activeStrategy?.matching || 0} 条`}
          </button>
          {remaining===0&&!canReset&&<small className="muted">当前已按默认位置拆完；点此可直接一键切换成所选位置。</small>}
        </div>

        {activeStrategy && <div className="linked-r-split-preview position-multi-preview">
          <div>
            <strong>靠近骨架 · {nearDisplay} 位置汇总（共 {activeStrategy.unique_near_count} 种）</strong>
            <div className="position-sample-thumbs">
              {activeStrategy.sample_near.map((smi, idx)=><div className="position-sample-thumb" key={smi}>
                <Mol smiles={smi} compact monochrome substituent alt={`${nearDisplay} 示例 ${idx+1}`}/>
              </div>)}
            </div>
            <small className="muted">以上不同基团均会归入 {nearDisplay} 的取值范围（一端接骨架，另一端接 {farDisplay}）</small>
          </div>
          <div>
            <strong>外侧位置 · {farDisplay} 位置汇总（共 {activeStrategy.unique_far_count} 种）</strong>
            <div className="position-sample-thumbs">
              {activeStrategy.sample_far.map((smi, idx)=><div className="position-sample-thumb" key={smi}>
                {isHydrogenSmiles(smi)
                  ? <span className="chip">氢 (H)</span>
                  : <Mol smiles={smi} compact monochrome substituent alt={`${farDisplay} 示例 ${idx+1}`}/>}
              </div>)}
            </div>
            <small className="muted">以上外侧基团均会归入 {farDisplay} 的取值范围</small>
          </div>
        </div>}

      </>}

      {unitStats.multi_unit > 0 && <div className="ai-linked-split-box" role="region" aria-label="多段片段智能分配">
        <div className="ai-linked-split-head">
          <strong>分配相连取代基</strong>
          <small className="muted">
            {catalog.ai_available ? '使用 AI 辅助分配，本机核对结果' : '使用本机算法分配和核对'}
          </small>
        </div>
        <p className="muted">两段片段依次分到 {nearDisplay} 和 {farDisplay}。三段及以上可填写拆分要求。</p>
        <div className="ai-linked-split-controls" {...prepareOnIntent('standard',catalog.ai_available&&!saving&&!busy)}>
          <input aria-label="多段拆分偏好" maxLength={200} value={instruction} disabled={saving||busy}
            placeholder={`可选：如「连接基和第一个环归 ${nearDisplay}，外侧基团归 ${farDisplay}」`}
            onChange={event=>{setInstruction(event.target.value);setExceptionAdvice(null)}}/>
          <button type="button" className="button secondary small" disabled={saving||busy} onClick={applyAi}>
            自动分配各 R 位取代基
          </button>
        </div>
        {remaining>0&&<PositionComparison key={JSON.stringify([path,name,assignmentsKey,instruction])}
          {...{path,name,assignments,instruction,labels,onApply}} available={catalog.exception_ai_available}
          busy={busy||saving} onBusy={onBusy}/>}
      </div>}

      {error&&<p className="field-error" role="alert">{error}</p>}
      {(report?.kind==='position'||report?.kind==='ai')&&<div className="linked-r-batch-report" role="status">
        {report.summary ? `${report.summary} ` : ''}
        已拆分并核对 <strong>{report.applied}</strong> 条分子。
        {report.kind==='ai'&&report.stats?.multi_unit>0&&Number.isInteger(report.stats.model)&&Number.isInteger(report.stats.local)&&
          <>多段拆分中模型建议 {report.stats.model} 条，本地规则 {report.stats.local} 条。</>}
        保存后更新权利要求草稿。
        {report.pending?.length>0&&<details className="inline-details"><summary>未匹配 {report.pending.length} 条</summary>
          <ul>{report.pending.map(row=><li key={row.id}>{row.id} · {row.reason}</li>)}</ul>
        </details>}
      </div>}
      {reviewCount>0&&<details className="inline-details" onToggle={event=>setReviewOpen(event.currentTarget.open)}>
        <summary>待确认 {reviewCount} 条（{reviewGroups.length} 组）</summary>
        <p className="muted">同组只需选择一次。未匹配或未通过还原的分子保留原有取值。</p>
        {reviewOpen&&catalog.exception_ai_available&&ringReviewGroups.length>0&&
          <div className="ai-linked-split-box" role="region" aria-label="环上 H 位点建议"
            {...prepareOnIntent('standard',!saving&&!busy)}>
            <div className="ai-linked-split-head">
              <strong>AI 拆分建议 · 环上 H 位点</strong>
              <small className="muted">WorkBuddy 从可还原的环上位点中给出建议，并逐条验证。</small>
            </div>
            <div className="ai-linked-input-row">
              <input aria-label="环上 H 位点要求" maxLength={300} value={instruction} disabled={saving||busy}
                placeholder="可选：填写环上位置的判定依据（例如优先取代在邻位/对位）"
                onChange={event=>{setInstruction(event.target.value);setExceptionAdvice(null)}}/>
            </div>
            <div className="ai-linked-action-row">
              <div className="ai-linked-action-meta">
                <label className="ai-checkbox-row"><input type="checkbox" aria-label="向 WorkBuddy 提供通式和示例分子结构"
                  checked={includeRepairStructures} disabled={saving||busy}
                  onChange={event=>setIncludeRepairStructures(event.target.checked)}/>
                  <span>向 WorkBuddy 提供通式和示例分子结构</span>
                </label>
                <small className="muted">默认仅发送候选片段、诊断摘要和要求；勾选仅用于本次请求。</small>
              </div>
              <button type="button" className="button primary small ai-action-btn" disabled={saving||busy} onClick={suggestRingHydrogen}>
                让 AI 分析待确认的分子
              </button>
            </div>
            <LinkedRepairPreview preview={exceptionAdvice?.repair_preview}/>
            {exceptionAdvice&&<div className="chain-class-list">
              {exceptionAdvice.recommendations.map(item=><ChainClassPreview key={item.ids[0]}
                item={{label:'环上 H 位点建议',reason:exceptionAdvice.summary||item.reason,ids:item.ids,examples:[item]}}
                labels={labels} action={<>
                  <button type="button" className="button secondary small" disabled={busy||saving||exceptionAdvice.repair_preview?.can_apply===false}
                    onClick={()=>applyRingAssignments(Object.fromEntries(item.ids.map(id=>[id,exceptionAdvice.assignments[id]])),true)}>
                    应用此组 {item.ids.length} 条
                  </button>
                  {ringPreview(item,item.cut,'advice')}
                </>}/>)}
            </div>}
          </div>}
        {reviewOpen&&reviewGroups.map(item=><section key={item.ids[0]} className="linked-r-original-box">
          <strong>{item.ids.length} 条 · {item.reason}</strong>
          <p className="muted">{item.ids.join('、')}</p>
          {item.original&&<Mol smiles={item.original} compact monochrome substituent alt="本组原片段"/>}
          {item.cuts.map(cut=><div className="linked-r-split-preview" key={JSON.stringify([cut.near,cut.far])}>
            <div><strong>{nearDisplay}</strong><Mol smiles={cut.near} compact monochrome substituent alt={`${nearDisplay} 候选片段`}/></div>
            <div><strong>{farDisplay}</strong>{isHydrogenSmiles(cut.far)?<span className="chip">
              {cut.kind==='ring_hydrogen'?'环上位点为 H':'氢 (H)'}
            </span>:
              <Mol smiles={cut.far} compact monochrome substituent alt={`${farDisplay} 候选片段`}/>}</div>
            <button type="button" className="button secondary small linked-r-review-action" disabled={saving||busy}
              onClick={()=>applyReviewCut(item,cut)}>对此组采用该拆分方式</button>
            {cut.kind==='ring_hydrogen'&&ringPreview(item,[cut.near,cut.far],'manual')}
          </div>)}
        </section>)}
      </details>}
      {reviewMessage&&<p role="status">{reviewMessage}</p>}
    </section>
  }

  return <section className="linked-r-batch" aria-label="按相同片段拆分">
    <div className="linked-r-progress-bar">
      <span>已拆完 <strong>{catalog.preserved} / {total}</strong> 条{remaining>0?`（还剩 ${remaining} 条待拆分，可连续叠加多种拆法）`:''}</span>
      <div className="linked-r-site-actions">
        {catalog.preserved>0&&<button type="button" className="text-button" disabled={saving||busy} onClick={rechoose}>重新选择切分位置</button>}
        {canReset&&<button type="button" className="text-button" disabled={saving||busy} onClick={reset}>恢复打开前状态</button>}
      </div>
    </div>
    {remaining===0 ? <div className="linked-r-batch-report" role="status">
      {report?.kind==='exact' ? `已核对并填入 ${report.applied} 条，` : ''}已完成全部 {total} 个分子的拆分。{canReset ? `点击下方「保存并重新核算」即可按位点重写整份权利要求草稿并新增 ${farDisplay} 段落。` : '如需按完全相同的单一保留片段重新拆分，可点击上方「重新选择切分位置」。'}
    </div> : !choice ? <p className="muted">
      {catalog.preserved ? `已拆完 ${catalog.preserved} 条，剩余 ${remaining} 条无共用相同片段，建议切回「按位置拆分」。`
        : '当前原片段没有可批量使用的相同片段，建议切回「按位置拆分」。'}
    </p> : <>
      <p className="muted">按完全相同的保留片段切分剩余 {nearDisplay}：左侧留在 {nearDisplay}，右侧自动拆到 {farDisplay}。</p>
      <Field label="选择拆法"><select aria-label="选择拆法" value={choice.retained_fragment} disabled={saving||busy} onChange={event=>{
        setSelected(event.target.value)
      }}>
        {catalog.options.map((option, index)=><option key={option.retained_fragment} value={option.retained_fragment}>
          拆法 {index+1} · 匹配 {option.matching} 条{option.hydrogen>0?`（含 ${option.hydrogen} 条氢）`:''}
        </option>)}
      </select></Field>
      {catalog.options.length>1&&<div className="linked-r-option-cards" role="listbox" aria-label="可选拆法图示">
        {catalog.options.slice(0, 6).map((option, index)=>{
          const active = option.retained_fragment === choice.retained_fragment
          return <button type="button" key={option.retained_fragment} role="option" aria-selected={active}
            className={'linked-r-option-card'+(active?' selected':'')} disabled={saving||busy}
            onClick={()=>{setSelected(option.retained_fragment)}}>
            <div className="linked-r-option-meta"><strong>拆法 {index+1}</strong><small>匹配 {option.matching} 条</small></div>
            <Mol smiles={option.retained_fragment} compact monochrome substituent alt={`拆法 ${index+1} 保留结构`}/>
          </button>
        })}
      </div>}
      <div className="linked-r-split-preview">
        <div>
          <strong>靠近骨架 · {nearDisplay} 保留</strong>
          <Mol smiles={choice.retained_fragment} compact monochrome substituent/>
          <small className="muted">一端接回母核骨架，另一端接 {farDisplay}</small>
        </div>
        <div>
          <strong>外侧支链 · {farDisplay} 取值示例</strong>
          {isHydrogenSmiles(choice.far_fragment)
            ? <div className="linked-site-preview"><span className="chip">氢 (H)</span></div>
            : <Mol smiles={choice.far_fragment} compact monochrome substituent/>}
          <small className="muted">其余匹配分子的支链会自动切到 {farDisplay}</small>
        </div>
      </div>
      {choice.hydrogen>0&&<small>{choice.hydrogen} 条短片段以氢作为 {farDisplay} 的取值。</small>}
      {choice.bridged>0&&<small>{choice.bridged} 条保留与 {choice.other_sites.join('、')} 的连接。</small>}
      <button type="button" className="button secondary" disabled={saving||busy} onClick={applyExact}>
        按这个拆法批量填写
      </button>
    </>}
    {error&&<p className="field-error" role="alert">{error}</p>}
    {report?.kind==='exact'&&remaining>0&&<div className="linked-r-batch-report" role="status">
      已核对并填入 {report.applied} 条{report.preserved?`，累计已填 ${report.preserved} 条`:''}。可以继续选择下一种拆法拆分剩余片段，或点击下方「保存并重新核算」。
      {report.pending.length>0&&<details className="inline-details"><summary>本轮未匹配 {report.pending.length} 条</summary>
        <ul>{report.pending.map(row=><li key={row.id}>{row.id} · {row.reason}</li>)}</ul>
      </details>}
    </div>}
  </section>
}

import React, { useEffect, useState } from 'react'
import { api } from '../../../services/api'
import { Busy, Mol } from '../../../components/WorkbenchUi'
import ComparisonControls, { useCutComparison } from '../drawing/CutComparison'
import { prepareAI, prepareOnIntent, usePreviewRequest } from '../../../services/aiPreview'
import { isHydrogenSmiles, directBondLabel } from './LinkedRSites'
import { ChainClassPreview, LinkedRReusePreview, LinkedRepairPreview } from './LinkedCutPreview'

export function LinkedChainBatch({path, name, assignments, labels, saving, busy, onApply, onBusy, onRetain, graph=false,
                           staged, setStaged, held, setHeld}) {
  const [catalog,setCatalog]=useState(null)
  const [error,setError]=useState('')
  const [message,setMessage]=useState('')
  const [activeGroup,setActiveGroup]=useState(null)
  const [analysisMode,setAnalysisMode]=useState('regular')
  const runPreview=usePreviewRequest(onBusy,setError)
  const [instruction,setInstruction]=useState('')
  const [includeRepairStructures,setIncludeRepairStructures]=useState(false)
  const [advice,setAdvice]=useState(null)
  const [reuse,setReuse]=useState(null)
  const {comparison,trial,chooseTrial,compare,clear}=useCutComparison({
    path,body:{group:name,assignments,excluded_ids:held},instruction,onError:setError,
    onBusy:pending=>{
      onBusy(pending)
      if (pending) {setAdvice(null);setReuse(null);setMessage('')}
    },
  })
  // Only the separate classification workflow can keep unfilled classes.
  const proposal=comparison ? trial?.proposal : advice
  const stagedIds=Object.keys(staged)
  const effectiveAssignments=React.useMemo(()=>({
    ...assignments, ...Object.fromEntries(Object.entries(staged).map(([id,entry])=>[id,entry.parts])),
  }),[assignments,staged])
  useEffect(()=>{
    let active=true
    setCatalog(null)
    setReuse(null)
    clear()
    api(path,{method:'POST',body:{group:name,assignments:effectiveAssignments}})
      .then(result=>{
        if (!active) return
        setCatalog(result)
        if (result.ai_available&&!Object.keys(staged).length&&result.pending_groups.some(group=>
          group.cuts?.length||group.ring_hydrogen_cuts?.length||group.optional_bond_cuts?.length)) prepareAI('standard')
      })
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[path,name,effectiveAssignments,clear])

  async function confirm(group, cut) {
    clearComparison()
    onBusy('本机正在核对所选切口…');setError('');setMessage('')
    try {
      const selected = Object.fromEntries(group.ids.map(id=>[id,effectiveAssignments[id]]))
      const result = await api(path,{method:'POST',body:{group:name,assignments:selected,review_cut:cut}})
      const partial=result.partial_assignments||{}
      setStaged(current=>{
        const next={...current}
        for (const [id,parts] of Object.entries(partial)) next[id]={parts,base:assignments[id]}
        for (const id of Object.keys(result.assignments)) delete next[id]
        return next
      })
      if (Object.keys(result.assignments).length) onApply(result.assignments)
      if (!Object.keys(partial).length)
        setMessage(`本组 ${Object.keys(result.assignments).length} / ${group.ids.length} 条通过结构还原检查。`)
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  function resetStaged() {
    setStaged({})
    setMessage('已重置未完成的分段选择。')
  }

  function clearComparison() {
    clear(); setAdvice(null); setReuse(null)
  }

  function holdForReview(ids) {
    setHeld(ids.length ? [...new Set([...held, ...ids])] : [])
    clearComparison()
    setMessage(ids.length ? '这类已留给人工。可以按剩余编号重新比较。' : '')
  }

  async function suggest(exceptions=false) {
    clearComparison()
    setMessage('')
    if (exceptions) setIncludeRepairStructures(false)
    const method = exceptions
      ? {ai_assign:true,review_exceptions:true,include_repair_structures:includeRepairStructures}
      : {ai_classify:true}
    const pending=exceptions?'正在请求 WorkBuddy 的异常建议…':catalog.ai_available?'正在请求 WorkBuddy 归类建议…':'本机正在按共同切口归类…'
    await runPreview(pending,path,{group:name,assignments,...method,instruction:instruction.trim()},result=>{
      if (exceptions) {
        const labels = {'ring_hydrogen':'环上 H 位点建议','single_bond':'单键直连建议',
          'terminal_ring_hydrogen':'末端环取 H 的新拆分方式','graph_cut':'连接段拆分方式建议'}
        result.classes = result.recommendations.map(item=>({
          label:labels[item.kind], reason:item.kind==='terminal_ring_hydrogen'?item.reason:result.summary||item.reason,
          ids:item.ids, examples:[item],
        }))
      }
      if (result.classes.length||result.repair_preview) setAdvice(result)
      else setMessage(result.skipped_groups||result.skipped_families
        ? '部分候选超出模型输入上限，本次没有通过校验的建议。可在下方核对待处理分组。'
        : '这批片段没有生成通过校验的建议。可在下方核对待处理分组。')
    })
  }

  async function previewReuse(group, cut, source) {
    onBusy('本机正在核对同类分子…');setError('');setMessage('');setReuse(null)
    try {
      const result = await api(path,{method:'POST',body:{
        group:name, assignments, reference_id:group.ids[0], review_cut:cut,
      }})
      setReuse({source,groupId:group.ids[0],cut:JSON.stringify(cut),result})
    } catch (err) { setError(err.message) }
    finally { onBusy('') }
  }

  function applyReuse() {
    const count = onApply(reuse.result.assignments,
      reuse.source==='advice'?Object.keys(reuse.result.assignments||{}):[])
    clearComparison()
    if (count) setMessage(`已填写 ${count} 条通过还原的取值，保存后更新草稿。`)
  }

  if (!catalog) return error ? <p className="field-error" role="alert">{error}</p>
    : <Busy>{graph?'正在核对相连取代基的连接位置…':'正在检查串联切口…'}</Busy>
  const cutKinds = ['cuts','ring_hydrogen_cuts','optional_bond_cuts']
  const reviewCuts = group => cutKinds.flatMap(kind=>group[kind]||[])
  const choices = catalog.pending_groups.filter(group=>reviewCuts(group).length)
  const hasRegular = !graph&&choices.some(group=>group.cuts.length>0)
  const hasGraphCuts=graph&&choices.some(group=>(group.cuts||[]).length>1)
  const canCompare=choices.some(group=>!group.more_segments&&reviewCuts(group).length>1)
  const hasExceptions = catalog.ai_available&&(hasGraphCuts||catalog.terminal_rule_available||
    choices.some(group=>group.ring_hydrogen_cuts?.length||group.optional_bond_cuts?.length))
  const focusedGroup = choices.find(group=>group.ids[0]===activeGroup) || choices[0]
  const manual = catalog.pending_groups.filter(group=>!reviewCuts(group).length)
  const choiceCount = choices.reduce((count,group)=>count+group.ids.length,0)
  const manualCount = manual.reduce((count,group)=>count+group.ids.length,0)
  const retained = catalog.retained_formula
  const retainable = retained ? Object.keys(retained.original.assignments).length : 0
  const available = Object.keys(catalog.assignments).length
  const suggested = new Map((proposal?.recommendations || []).map(group=>[group.ids[0],group.option]))
  const classes = proposal?.classes || []
  const adviceCanApply=proposal?.repair_preview?.can_apply!==false
  const remaining = classes.reduce((count,item)=>count+item.ids.length,0)
  function reuseControls(group, cut, source) {
    if (graph||held.length) return null
    const serialized = JSON.stringify(cut)
    const kind = cutKinds.find(key=>group[key]?.some(candidate=>JSON.stringify(candidate)===serialized))
    if (!kind||!choices.some(other=>other!==group&&other[kind]?.length)) return null
    return <>
      <button type="button" className="button secondary small" disabled={saving||busy||(source==='advice'&&!adviceCanApply)}
        onClick={()=>previewReuse(group,cut,source)}>预览同类分子</button>
      {reuse?.source===source&&reuse.groupId===group.ids[0]&&reuse.cut===serialized&&
        <LinkedRReusePreview result={reuse.result} labels={labels}
          disabled={saving||busy||(source==='advice'&&(!adviceCanApply||reuse.result.repair_preview?.can_apply===false))} onApply={applyReuse}/>}
    </>
  }
  function applyClasses(selected) {
    const proposed = Object.fromEntries(selected.flatMap(item=>item.ids.map(id=>[id,proposal.assignments[id]])))
    const repairIds=selected.flatMap(item=>item.ids).filter(id=>Object.hasOwn(proposal.assignments||{},id))
    const count = onApply(proposed,repairIds)
    setMessage(`已填写 ${count} 条通过还原的取值，保存后更新草稿。`)
    if (comparison) {
      clearComparison()
      return
    }
    setAdvice(current=>{
      const left = current.classes.filter(item=>!selected.includes(item))
      return left.length ? {...current, classes:left,
        recommendations:current.recommendations.filter(item=>!Object.hasOwn(proposed,item.ids[0]))} : null
    })
  }
  const regularCount = choices.filter(group=>group.cuts.length>0).reduce((sum,group)=>sum+group.ids.length,0)
  const exceptions=hasExceptions&&(!hasRegular||analysisMode==='exceptions')
  const graphIds=graph?choices.filter(row=>!row.more_segments&&row.cuts.length>1).flatMap(row=>row.ids):[]
  const analysisLabel=graph
    ? '可分析 '+graphIds.length+' 条'+(graphIds.length<=4?'（编号 '+graphIds.join('、')+'）':'')
    : exceptions?'特殊环与单键省略':'常规拆分方式 · '+regularCount+' 条'
  return <section className="linked-r-batch" aria-label={graph?'相连变量按端点拆分':'串联变量按位置拆分'}>
    <div className="linked-counts" role="status">
      <span>已还原 <strong>{catalog.preserved} / {catalog.total}</strong></span>
      {choiceCount>0&&<span>有候选 <strong>{choiceCount} 条</strong></span>}
      {manualCount>0&&<span>暂无拆分方式 <strong>{manualCount} 条</strong></span>}
    </div>
    {stagedIds.length>0&&<div className="linked-r-original-box">
      <p className="muted">已暂存当前段的拆分方式。{stagedIds.length} 条还需确认其他相连段，整条还原通过后才会写入草稿。</p>
      <button type="button" className="button secondary small" disabled={busy||saving} onClick={resetStaged}>重置未完成的分段选择</button>
    </div>}
    {available>0&&<div className="linked-chain-quick-row">
      <span className="muted">仅一种拆分方式能还原</span>
      <button type="button" className="button primary small" disabled={busy||saving}
        onClick={()=>{clearComparison();onApply(catalog.assignments)}}>应用 {available} 条唯一拆分方式</button>
    </div>}
    {(hasRegular||hasExceptions||canCompare)&&stagedIds.length===0&&<div className="ai-linked-split-box cut-analysis" role="region" aria-label="相似片段归类">
      {(hasRegular||hasExceptions)&&<div className="cut-analysis-row"
        {...prepareOnIntent('standard',catalog.ai_available&&!busy&&!saving&&!held.length)}>
        {hasRegular&&hasExceptions ? <select aria-label="分析范围" disabled={busy||saving} value={analysisMode}
          onChange={event=>{setAnalysisMode(event.target.value);setIncludeRepairStructures(false);clearComparison();setError('');setMessage('')}}>
          <option value="regular">常规拆分方式 · {regularCount} 条</option>
          <option value="exceptions">特殊环与单键省略</option>
        </select> : <strong>{analysisLabel}</strong>}
        {catalog.ai_available&&<input aria-label="串联变量分配要求" value={instruction} maxLength={300} disabled={busy||saving}
          placeholder="拆分偏好（选填）" onChange={event=>{setInstruction(event.target.value);clearComparison();setError('');setMessage('')}}/>}
        <button type="button" className="button primary small" disabled={busy||saving||held.length>0}
          onClick={()=>suggest(exceptions)}>{catalog.ai_available?'推荐取代基拆分方案':'本机归类'}</button>
      </div>}
      {catalog.ai_available&&(hasRegular||hasExceptions)&&<div className="cut-sharing">
        <small>WorkBuddy 将接收偏好、候选片段及{exceptions?'诊断信息':'切口特征'}。</small>
        {exceptions&&<label className="ai-checkbox-row"><input type="checkbox" aria-label="向 WorkBuddy 提供通式和示例分子结构"
          checked={includeRepairStructures} disabled={busy||saving} onChange={event=>setIncludeRepairStructures(event.target.checked)}/>
          本次附上通式和示例分子结构
        </label>}
      </div>}
      {held.length>0&&<small className="muted">已留 {held.length} 条给人工。取消保留后可整批归类。</small>}
      {canCompare&&<ComparisonControls {...{held,comparison}} selectedTrial={trial?.trial}
        advanced
        emptyHint={graph&&!held.length&&`请展开“待确认 ${choiceCount} 条”逐组核对。${manualCount?'另有 '+manualCount+' 条暂无候选。':''}`}
        chooseTrial={option=>{chooseTrial(option);setReuse(null)}}
        busy={busy||saving} available={catalog.ai_available} onCompare={compare} onClear={()=>holdForReview([])}/>}
      {proposal&&<div className="linked-r-batch-report">
        <p role="status">建议 {remaining} 条，归为 {classes.length} 类。
          另有 {proposal.remaining_groups} 个原片段组待确认。</p>
        <LinkedRepairPreview preview={proposal.repair_preview}/>
        {!!proposal.skipped_groups&&<p>其中 {proposal.skipped_groups} 组超出本次模型输入上限，已保留原片段。</p>}
        {!!proposal.skipped_families&&<p>{proposal.skipped_families} 个候选类别超出模型输入上限，未参与本次归类。</p>}
        <div className="chain-class-list">{classes.map(item=>{
          const example = item.examples[0]
          const group = example&&choices.find(candidate=>candidate.ids[0]===example.ids[0])
          return <ChainClassPreview key={item.ids[0]} item={item} labels={labels} action={<>
            <button type="button" className="button secondary small" disabled={busy||saving||!adviceCanApply}
              onClick={()=>applyClasses([item])}>应用此类 {item.ids.length} 条</button>
            {comparison&&<button type="button" className="text-button" disabled={busy||saving}
              onClick={()=>holdForReview(item.ids)}>这类留给人工</button>}
            {!comparison&&group&&reuseControls(group,example.cut,'advice')}
          </>}/>
        })}</div>
        <button type="button" className="button primary small" disabled={busy||saving||!adviceCanApply}
          onClick={()=>applyClasses(classes)}>应用全部 {classes.length} 类</button>
      </div>}
    </div>}
    {choiceCount>0&&<details className="inline-details linked-chain-section">
      <summary>待确认 {choiceCount} 条（{choices.length} 组）</summary>
      {choices.map(group=>{
        const opened = group===focusedGroup
        const recommended = suggested.get(group.ids[0])
        const cuts = reviewCuts(group)
        return <section className="linked-r-original-box" key={group.ids[0]}>
          {choices.length===1 ? <p className="muted">编号：{group.ids.join('、')}</p> :
            <button type="button" className="text-button chain-group-toggle" aria-expanded={opened}
              onClick={()=>setActiveGroup(group.ids[0])}>{group.ids.join('、')} · {cuts.length} 种拆分方式</button>}
          {!!group.ring_hydrogen_cuts?.length&&<p className="muted">请选择与通式定义一致的环上 H 位点。</p>}
          {!!group.optional_bond_cuts?.length&&<p className="muted">候选中的单键直连表示此处没有独立片段。</p>}
          {recommended&&<small className="muted">归类建议拆分方式 {recommended}</small>}
          {opened&&<>
            {group.original&&<div className="linked-r-original-preview">
              <span className="muted">本组拆分前原片段：</span>
              <Mol smiles={group.original} compact monochrome substituent alt="本组原片段"/>
            </div>}
            {cuts.map((cut,index)=><div className="linked-r-split-preview" key={JSON.stringify(cut)}>
              {cut.map((smiles,i)=><div key={group.sites[i]}>
                <strong>{labels[group.sites[i]]||group.sites[i]}</strong>
                 {isHydrogenSmiles(smiles)?<span className="chip">H</span>
                   :directBondLabel(smiles)?<span className="chip">{directBondLabel(smiles)}</span>
                   :<Mol smiles={smiles} compact monochrome substituent alt={`${labels[group.sites[i]]||group.sites[i]} 候选片段`}/>}
              </div>)}
              <div className="linked-r-cut-actions">
                {reuseControls(group,cut,'manual')}
                <button type="button" className="button secondary small linked-r-review-action" disabled={saving||busy}
                  onClick={()=>confirm(group,cut)}>对此组采用拆分方式 {index+1}</button>
              </div>
            </div>)}
          </>}
        </section>
      })}
    </details>}
    {retained&&<details className="chain-retain-option">
      <summary>{retainable} 条可按原通式整批保留</summary>
      <div className="chain-class-content">
        <p>本组将采用两条通式。{Object.keys(retained.extended.assignments).length} 条使用新通式，
          {retainable} 条沿用增加变量前的通式。两组会一起重新核算。</p>
        <Mol smiles={retained.original.core} xSites={retained.original.x_sites || Number(Boolean(retained.original.x1))}
          compact monochrome alt="用于保留剩余分子的原通式"/>
        <button type="button" className="button primary small" disabled={busy||saving}
          onClick={()=>onRetain(retained)}>采用两条通式并重算</button>
      </div>
    </details>}
    {manualCount>0&&<details className="inline-details">
      <summary>{retained?'查看原通式保留原因':`需核对 ${manualCount} 条（${manual.length} 组）`}</summary>
      <ul>{manual.map(group=><li key={group.ids[0]}>{group.ids.join('、')} · {group.reason}</li>)}</ul>
    </details>}
    {message&&<p role="status">{message}</p>}
    {error&&<p className="field-error" role="alert">{error}</p>}
  </section>
}

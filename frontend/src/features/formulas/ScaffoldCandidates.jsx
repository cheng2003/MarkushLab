import React, { useEffect, useRef, useState } from 'react'
import { Layers, Pencil } from 'lucide-react'
import { api, fileUrl } from '../../services/api'
import { Field } from '../../components/WorkbenchUi'
import { atomSiteCount } from './ruleModel'

// The advanced entry allows replacing a single series before the first draft.
export function useScaffoldCandidates(root,batch,jobs) {
  const [candidate,setCandidate]=useState('')
  const coreInput=useRef(null)
  const [candidateResult,setCandidateResult]=useState(null)
  const [choices,setChoices]=useState({})
  const [candidateError,setCandidateError]=useState('')
  const job=jobs.find(item=>item.target===batch?.id && ['scaffolds','decompose'].includes(item.kind))
  const currentCandidates = candidateResult?.jobId===job?.id ? candidateResult : null
  const proposal = currentCandidates?.candidates ?? []
  const buildingCandidates=job?.status==='queued'||job?.status==='running'
  useEffect(()=>{
    if(job?.status!=='done') {
      if(buildingCandidates) {setChoices({});setCandidateError('')}
      return
    }
    let alive=true
    api(root+'/jobs/'+job.id).then(({result})=>{
      if(!alive) return
      const candidates = result.candidates ?? [
        {id:'D1',core:null,groups:result.groups,pending:result.pending,input_ids:[]},
      ]
      setChoices({});setCandidateResult({jobId:job.id,candidates});setCandidateError('')
    }).catch(error=>{if(alive)setCandidateError(error.message)})
    return()=>{alive=false}
  },[root,job?.id,job?.status,buildingCandidates])
  const chosen = item => item.alternatives?.find(option=>option.id===choices[item.id]) ?? item
  const proposals=proposal.flatMap(item=>chosen(item).groups)
  function fillCore(core) {
    setCandidate(core)
    const input=coreInput.current
    input.form.scrollIntoView({block:'center'})
    input.focus({preventScroll:true})
  }
  return {job,buildingCandidates,proposal,proposals,chosen,setChoices,candidateError,
    candidate,setCandidate,coreInput,fillCore}
}

export function ScaffoldPanel({candidates,project,batch,version,outcome,old,waitingForVersion,batchAction,
  changeBatch,selectMolecule,openEditor,run,refresh}) {
  const {job,buildingCandidates,proposal,chosen,setChoices,candidateError,
    candidate,setCandidate,coreInput,fillCore}=candidates
  const root='/projects/'+project
  const stage1Structure=!version||version.revision.stage===1
  return <section className="panel"><div className="panel-head"><div><h2>{outcome?.prior_comparison?.length?'指定现有技术对照':'候选骨架'}</h2>
      <p>{outcome?.prior_comparison?.length?'命中结果用于定位证据。':'可使用已标注 R 位的骨架重做拆分。'}</p></div>
      {!old&&!version&&!waitingForVersion&&batch ? <button type="button" className="button secondary small"
        disabled={buildingCandidates||batchAction} onClick={()=>changeBatch('regenerate-scaffolds','候选骨架已重新排队。')}>
        重新生成候选</button> : <Layers size={19}/>}</div>
      {outcome?.prior_comparison?.map(item=><details className="inline-details" key={item.claim_id+item.document_id}>
        <summary>{item.claim_id} · {item.title} · {{structure_hit:'明确结构命中',manual_required:'待人工核查',no_hit_in_confirmed_structures:'已录入结构未命中'}[item.status]}</summary>
        {item.matches.map(match=><div className="list-row" key={match.evidence_id}><div><strong>{match.label}</strong><small>{match.smiles}</small></div>
          <a target="_blank" rel="noreferrer" href={fileUrl(project,item.document_id,match.page)}>第 {match.page} 页</a></div>)}
        <a className="text-button" target="_blank" rel="noreferrer" href={fileUrl(project,item.document_id)}>查看对比原件</a>
      </details>)}
      {!outcome?.prior_comparison?.length&&proposal.map(item=><React.Fragment key={item.id}><div className="list-row">
        <div><strong>{item.id} · {item.core||'指定骨架'}</strong><small>{item.method==='fixed_structure'?'单分子固定结构':item.groups.length+' 组候选结构'} · {item.pending.length} 条待确认</small>
        {item.alignment_review&&<small>桥接位置{item.alignment_review.status==='review'?'待复核':'未核完'}，已保留原分组 · {item.alignment_review.ids.join('、')}</small>}
        {item.search_limited&&<small>公共骨架搜索达到时限，按当前候选继续核对</small>}</div>
        {!old&&item.core&&!item.groups.some(group=>atomSiteCount(group))&&<button type="button" className="text-button" onClick={()=>fillCore(item.core)}>填入骨架</button>}</div>
        {!version&&item.alternatives?.length>0&&<details className="inline-details">
          <summary>比较通式 · {item.input_ids.length} 个分子均通过还原与覆盖核算</summary>
          {[item,...item.alternatives].map(option=><div className="list-row" key={option.id}>
            <div><strong>{option.id}</strong><small>{option.groups[0].core}</small></div>
            <button type="button" className="text-button" aria-label={'使用候选 '+option.id}
              disabled={chosen(item).id===option.id} onClick={()=>{
                setChoices(previous=>({...previous,[item.id]:option.id}))
                selectMolecule(item.input_ids[0])
              }}>{chosen(item).id===option.id?'当前使用':'用于基础稿'}</button>
          </div>)}
        </details>}
      </React.Fragment>)}
      {(candidateError||job?.status==='failed')&&<p className="panel-padding field-error">{candidateError||job.error}</p>}
      {!old&&<form className="panel-padding custom-core" onSubmit={e=>{e.preventDefault();run(async()=>{
        await api(root+'/batches/'+batch.id+'/decompose',{method:'POST',body:{core:candidate}})
        await refresh()
      },'指定骨架已排队。')}}>
        <Field label="指定骨架"><div className="input-action"><input ref={coreInput} aria-label="指定骨架 SMILES" value={candidate} onChange={e=>setCandidate(e.target.value)} required placeholder="支持 [*:1]、[R1]、R1、* 或 ChemDraw SMILES"/>
          <button className="button secondary small" type="button" aria-label="绘制指定骨架"
            onClick={()=>openEditor(candidate,setCandidate,{formulaInput:stage1Structure,title:'绘制指定骨架'})}><Pencil size={14}/>绘制</button></div></Field>
        <button className="button secondary small" disabled={!candidate}>重新拆分</button></form>}
  </section>
}

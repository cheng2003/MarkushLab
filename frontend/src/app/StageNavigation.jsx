import React,{useState} from 'react'
import {Check, ChevronRight, LockKeyhole} from 'lucide-react'
import {scopeWarnings} from '../features/revisions/DraftOverview'
import {titles} from '../features/projects/projectToolNames'

const stages=['','基础通式','分层撰写','现有技术对照']
export const draftNames=['','基础稿','分层稿','修订稿']
const mainTools={2:'layers',3:'prior'}
const stepFor={rules:'design',scaffold:'design',variables:'design',limits:'scope',assignments:'check',approval:'check',layers:'scope',prior:'scope',draft:'document'}
const auxiliary=['materials','history','opinions']
const writingSteps={
  2:[['reference','参考专利'],['scope','分层与上位概括'],['document','分层稿正文与导出']],
  3:[['reference','对照材料'],['analysis','差异分析'],['scope','修订建议'],['document','修订稿正文与导出']],
}
const basicSteps=[['import','导入化合物'],['design','通式设计'],['check','取代基核对'],['document','正文与导出']]

function prerequisite(stage,state){
  const revision=state?.version?.revision
  if(stage===1)return ''
  if(!state)return '请先新建项目或导入化合物。'
  if(!state.layering_enabled&&(stage===2||revision?.stage===2&&!revision.reviewed_at))
    return '当前账号未开放分层撰写。可从版本记录查看基础稿和修订稿。'
  if(revision?.stage>=stage||revision?.reviewed_at)return ''
  if(!revision)return '请先保存基础稿，再在「稿件审核」中确认。'
  return '当前'+draftNames[revision.stage]+'已保存，请在「稿件审核」中确认。'
}

// The server cursor holds an editing position. Opening another stage from a
// confirmed source or inspecting history must not change that position.
export function useStageNavigation(workspace,storageKey){
  const {state,cursor,navigate}=workspace
  const revision=state?.version?.revision
  const head=revision?.id
  const batch=state?.batch?.id
  const current=revision?.stage||1
  const [requested,setRequested]=useState(null)
  const [progress,setProgress]=useState(null)
  const [stored,setStored]=useState(()=>{
    try{return JSON.parse(sessionStorage.getItem(storageKey))}catch{return null}
  })
  // Version history is project-wide. Keep an explicitly opened list visible
  // even when an in-flight scheme switch finishes just after the click.
  const [transfer,setTransfer]=useState(null)
  // Only follow a save made in this panel, within the same batch. An unrelated
  // head change (e.g. a save in another tab) must still close the editor.
  const decision=transfer?.panel===stored&&stored?.batch===batch&&transfer?.id===head&&current===1?transfer:null
  const staleManual =
    stored?.tool === 'scaffold' &&
    (!state?.batch?.valid || state.project.head_id || cursor?.mode !== 'provided')
  const panel =
    !stored || stored.batch !== batch || !Object.hasOwn(titles, stored.tool) || staleManual
      ? null
      : stored.head === head || decision
        ? stored
        : stored.tool === 'history'
          ? { tool: 'history' }
          : null
  const selected=panel?.selected||null
  const step=cursor?.step||'import'
  const main=current>1?({design:'rules',check:'approval',document:'draft'}[step]||mainTools[current]):null
  const tool=panel?.tool||main
  const inferred=tool==='layers'?2:tool==='prior'?3:selected?1:current
  const stage=stages[panel?.stage]?panel.stage:inferred
  const filter=panel?.filter
  const primaryView=stage>1&&tool===mainTools[stage]
  const activeStep=primaryView?(panel?.phase||(stage>current?'reference':'scope'))
    :stepFor[tool]||(stage!==current?'scope':stepFor[main]||step)
  const inHistory=!!selected||!!filter
  const blocked=tool==='history'||tool==='materials'?''
    :(tool==='opinions'||tool==='layers'||stage===2)&&!state?.layering_enabled?prerequisite(2,state)
    :!selected?prerequisite(stage,state):''
  function keepReview(id,position){
    if(id&&!selected&&current===1&&['assignments','rules'].includes(panel?.tool))
      setTransfer({id,panel:stored,...position})
  }
  function remember(next){
    setTransfer(null)
    const value=next?{...next,head,batch}:null
    setRequested(null)
    setStored(value)
    try{
      if(value)sessionStorage.setItem(storageKey,JSON.stringify(value))
      else sessionStorage.removeItem(storageKey)
    }catch{}
  }
  function changeStep(change){
    if(stage>1&&['reference','analysis','scope'].includes(change.step)){
      remember({tool:mainTools[stage],stage,phase:change.step})
      if(stage===current&&step!=='scope')navigate({step:'scope'})
      return
    }
    remember(null)
    navigate(change)
  }
  function open(name,target=null,targetStage,group){
    if(!name){remember(null);return}
    if(name==='sources'&&stage===3){
      remember({tool:'history',stage,filter:'sources',from:'prior',returnPhase:activeStep})
      return
    }
    if(auxiliary.includes(name)){
      const from=auxiliary.includes(tool)?panel?.from:panel?.tool
      remember({tool:name,stage:inHistory?current:stage,from:inHistory?null:from,
        returnPhase:primaryView?activeStep:panel?.returnPhase})
      return
    }
    const nextStage=targetStage||(name==='layers'?2:name==='prior'?3:target?1:current)
    const phase=name===mainTools[nextStage]&&!target?
      (auxiliary.includes(tool)&&panel?.from===name?panel.returnPhase:
        name==='layers'&&tool==='opinions'?'scope':undefined):undefined
    remember({tool:name,selected:target,group,stage:nextStage,phase,from:target&&tool==='history'?panel?.from:null})
    const destination=name==='limits'&&current===1&&step==='document'?'document':stepFor[name]
    if(!target&&nextStage===current&&batch&&destination!==step)navigate({step:destination})
  }
  function switchStage(next){
    if(prerequisite(next,state)){setRequested(next);return}
    setRequested(null)
    if(next<current){
      remember({tool:'history',filter:next,stage:next})
    }else if(next>current){
      open(mainTools[next])
    }else{
      remember(null)
      if(current===1&&step==='scope')navigate({step:'check'})
      if(current>1&&step!=='scope')navigate({step:'scope'})
    }
  }
  function close(){
    if((selected||auxiliary.includes(tool))&&panel?.from&&Object.hasOwn(stepFor,panel.from))open(panel.from)
    else if(!inHistory&&current>1&&!auxiliary.includes(tool)&&stage===current)changeStep({step:'scope'})
    else remember(null)
  }
  const reason=requested&&prerequisite(requested,state)
  function openApproval(){
    if(!reason||!revision||revision.reviewed_at)return
    // Bind the destination to this batch and revision. Ordinary review still opens layering.
    remember({tool:'approval',stage:current,approvalTarget:requested})
    if(step!=='check')navigate({step:'check'})
  }
  // An unapproved source may be prepared here, but never enters the layered workflow.
  const preparing=stage===1&&!tool&&step==='scope'&&!!state?.layering_enabled
  return {stage,preparing,requested,step:activeStep,tool,decision,keepReview,openApproval,approvalTarget:panel?.approvalTarget,setProgress,progress:progress?.head===head&&progress?.stage===stage?progress:null,group:panel?.group,selected,filter,blocked,reason,inHistory,open,close,switchStage,changeStep,
    primary:!inHistory&&primaryView}
}

function completed(state){
  const {batch,version}=state||{}
  const result=version?.job.result
  const validation=result?.validation
  const reviewed=!!version?.revision?.reviewed_at
  const passed=validation?.status==='verified'&&result.verified_ids?.length===batch?.records.length&&
    !validation.issues?.length&&!result.alignment?.review_ids?.length&&!result.alignment?.unassessed_ids?.length&&
    !result.drawing_summary?.rows?.some(r=>r.review||(r.status==='unmatched'&&!r.retained?.length))&&
    !batch?.records.some(r=>r.warnings?.length||r.problems.length)
  const scope=result?.draft_scope
  const scopePassed=!!scope&&!scopeWarnings(scope)&&!!result.exact
  return {
    done:{
      import:!!batch,
      design:!!version,
      // Auto-verification passing does not mean a human has reviewed the results yet.
      check:passed&&reviewed,
      scope:scopePassed&&reviewed,
    },
    autoReady:{check:passed,scope:scopePassed},
  }
}

export function StageTabs({stage,state,onStage,loading}){
  return (
    <nav className="v2-stages" aria-label="项目工作台">
      {[1,2,3].map(id=>{
        const hint=prerequisite(id,state)
        return <button key={id} disabled={loading} aria-label={stages[id]} aria-current={stage===id?'page':undefined}
          data-locked={hint?'true':undefined}
          title={hint||draftNames[id]} aria-description={hint||draftNames[id]}
          onClick={()=>onStage(id)}>
          <span className="v2-stage-num" aria-hidden="true">{id}</span>{stages[id]}
          {hint&&<LockKeyhole size={12}/>}
        </button>
      })}
    </nav>
  )
}

export default function StageNavigation({state,route,onStep,visited,onOpenApproval}){
  const {stage,step,inHistory,blocked,reason}=route
  const revision=state?.version?.revision
  const ready=stage===revision?.stage
  const steps=stage===1?basicSteps:writingSteps[stage]
  const stage1=stage===1?completed(state):null
  const done=stage===1?stage1.done:{
    reference:route.progress?.reference??ready,analysis:route.progress?.analysis??(ready&&!!state.version.job.result),
    scope:ready&&!!state.version.job.result}
  const autoReady=stage===1?stage1.autoReady:{}
  // A pre-draft review is optional. Keep the saved cursor on design until a
  // revision exists, so leaving this tool cannot open an empty review table.
  const onManualCheck = state?.project?.head_id ? null : route.onManualCheck
  const inManual = route.tool === 'scaffold'
  const manualStep = inManual || onManualCheck ? 'check' : null
  const activeStep = inManual ? 'check' : stage > 1 && ['design', 'check'].includes(step) ? 'scope' : step
  function needs(id){
    if(stage>1)return !ready&&id==='document'?'请先保存'+draftNames[stage]+'。':''
    if(!state?.batch&&id!=='import')return '请先导入化合物。'
    if(!revision&&!['import','design'].includes(id))return '请先在通式设计中保存基础稿。'
    return ''
  }
  const activeIndex=steps.findIndex(([key])=>key===activeStep)
  // A visible step can be explored before it is actionable.
  const next=route.tool==='approval'||(stage===1&&activeStep==='check'&&!autoReady.check&&!revision?.reviewed_at)?-1:steps.findIndex(([id],i)=>{
    if(activeIndex<0||i<=activeIndex||done[id]||needs(id))return false
    if(stage===2)return id!=='scope'||done.reference
    if(stage===3)return id==='scope'?done.analysis:id==='document'&&ready
    return true
  })
  const unlockHint =
    stage === 1
      ? !state?.batch
        ? '先导入化合物解锁后续步骤'
        : manualStep
          ? '手动核对可选，保存基础稿后可导出'
          : !revision
            ? '保存基础稿后可核对并导出取代基'
            : ''
      : !ready
        ? '保存' + draftNames[stage] + '后可核对与导出'
        : ''
  const canJumpApproval=!!(reason&&!blocked&&onOpenApproval&&revision&&!revision.reviewed_at&&(state?.layering_enabled||route.requested===3&&revision.stage===1))
  return <>
    {route.preparing&&<div className="v2-reason">
      <button className="button secondary small" onClick={()=>onStep({step:'check'})}>返回基础通式</button>
      <span>当前查看基础稿的范围定义。{revision?.reviewed_at?'已确认，仅供查看。':'保存文字会更新基础稿，确认后才能生成分层稿。'}</span>
    </div>}
    {!route.preparing&&!inHistory&&!blocked&&<nav className="v2-steps" aria-label="工作步骤">
      {steps.map(([id,title],i)=>{
        const hint = id === manualStep ? '' : needs(id)
        const active=activeStep===id
        const seen=stage===1&&!!visited[id]&&!!autoReady[id]&&!done[id]
        const pendingHuman=!active&&!hint&&!done[id]&&!!autoReady[id]&&!seen
        const status=active?'当前步骤':done[id]?'已完成':seen?'已查看，尚未审核':pendingHuman?'系统已核算，请进入人工核对':i===next?'下一步':''
        return <React.Fragment key={id}>
          {i>0&&<ChevronRight size={14} className="v2-steps-arrow" aria-hidden="true"/>}
          <button disabled={!!hint} title={hint||status||'点击切换至此步骤'} aria-description={hint||status}
            aria-current={active?'step':undefined} className={active?'here':done[id]?'done':i===next?'next':''}
            onClick={id === manualStep ? onManualCheck : () => onStep({ step: id })}>
            <span className="v2-step-badge">{!active&&done[id]?<Check size={12}/>:hint?<LockKeyhole size={11}/>:i+1}</span>
            {id === manualStep ? titles.scaffold : id === 'import' && state?.batch ? '输入清单' : title}
            {stage===1&&i===next&&<small className="v2-step-tag forward" aria-hidden="true">下一步</small>}
            {pendingHuman&&i!==next&&<small className="v2-step-tag pending">待核对</small>}
          </button>
        </React.Fragment>
      })}
      {unlockHint&&<span className="v2-steps-hint"><LockKeyhole size={12}/>{unlockHint}</span>}
    </nav>}
    {reason&&!blocked&&<div className="v2-reason" role="status">
      <span>{reason}</span>
      {canJumpApproval&&route.requested===2&&stage===1&&state?.layering_enabled&&<button className="button secondary small" onClick={()=>onStep({step:'scope'})}>准备分层范围草稿</button>}
      {canJumpApproval&&<button className="button secondary small" onClick={onOpenApproval}>前往稿件审核</button>}
    </div>}
  </>
}

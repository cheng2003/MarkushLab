import { formulaStatus, poll, readFormula } from '../../services/workspaceRequests'
import template from '../../molecules-template.xlsx?url'
import { reviewLabel } from '../../app/workspaceStatus'
import React, { useEffect, useRef, useState } from 'react'
import { ArrowRight, Atom, ChevronLeft, ChevronRight, Check, CircleAlert, Download, FileText, FlaskConical, Layers, Pencil, ZoomIn } from 'lucide-react'
import { api, revisionWordUrl, fileUrl, issueName, kindName, stageName } from '../../services/api'
import { ActionStatus, Badge, Busy, Empty, Modal, Mol } from '../../components/WorkbenchUi'
import FormulaSubstituents from './FormulaSubstituents'
import Stage1Overview from '../revisions/DraftOverview'
import { useMoleculeTrace } from '../substituents/review/useMoleculeTrace'
import { ScaffoldPanel, useScaffoldCandidates } from './ScaffoldCandidates'
import { readScheme, SchemePreview } from '../revisions/SchemePreview'
import { RevisionReview } from '../revisions/RevisionReview'
import '../../styles/draftWorkspace.css'
import { ProjectDrawing } from '../substituents/drawing/BatchDrawing'
import { DrawingSummary } from '../substituents/drawing/DrawingReview'
import GenerationProgress from '../../components/GenerationProgress'
import InputAssignmentTrace from '../substituents/review/InputAssignmentTrace'
import { AssignmentDecisions } from '../substituents/review/AssignmentDecisions'
import { LinkedRDialog } from '../substituents/linked/LinkedRChoices'
import Stage1ClaimPreview from '../claims/ClaimPreview'
import { saveCombinationLimits, useStage1Save } from '../revisions/RevisionSave'
import { draftFigures } from '../claims/draftFigures'
import TotalFormulaComparison, { AssistedFormulaControls } from './TotalFormulaComparison'
import ModelDesignChoices from './ModelDesignChoices'
import { defaultClaim, uniqueCombos, copy, atomSiteCount, hasVariables } from './ruleModel'
import { LinkedCutSuggestionButton, groupFindings, CoreReview, FindingGroup } from './StructureFindings'
import { RuleEditor } from './RuleEditor'

export { RuleEditor }

function drawingFollowUp(summary,groups) {
  if (!summary) return null
  const {rows,applied}=summary
  const pending=rows.filter(r=>r.status==='undecided').length
  const excluded=rows.filter(r=>r.status==='excluded').length
  const unmatched=rows.filter(r=>r.status==='unmatched').length
  if (!pending&&!excluded&&!unmatched) return null
  // A group can be renamed. Only a unique owner of all applied rows identifies this drawing.
  const ids=new Set(rows.filter(r=>r.status==='automatic'||r.status==='selected').map(r=>r.id))
  const owners=groups.filter(g=>Object.keys(g.assignments).some(id=>ids.has(id)))
  const formula=owners.length===1&&ids.size===applied&&[...ids].every(id=>Object.hasOwn(owners[0].assignments,id))
    ? owners[0] : undefined
  const text=[pending&&`拆分方式待选 ${pending} 条`,excluded&&`排除例外 ${excluded} 条`,
    unmatched&&`暂未匹配 ${unmatched} 条`].filter(Boolean).join(' · ')
  return {text,formula}
}

function useTotalResponse(path, job) {
  const [response, setResponse] = useState(null)
  useEffect(()=>{
    if(!path||job?.status!=='done') return
    return poll(async signal=>{
      const result=await readFormula(path,job.id,signal)
      if(!signal.aborted)setResponse({id:job.id,path,result})
    },error=>setResponse({id:job.id,path,error:error.message}))
  },[path,job?.id,job?.status])
  return job?.status==='done'&&response?.id===job.id&&response.path===path ? response : null
}

export default function StructureTools({ project,mode,drawingMode,actor,direct,data,initialLine,decision,version,versionSwitching=false,selectedRefs,reviewable,run,refresh,openEditor,onSaved:commit,onLayering,afterReview,onRestore }) {
  const root='/projects/'+project
  const navigationRef=useRef(null)
  const differencesRef=useRef(null)
  const {saveChange,confirmation}=useStage1Save(root)
  const batch=data.batch
  const [dialog,setDialog]=useState(null)
  const [batchTask,setBatchTask]=useState(null)
  const batchAction=Boolean(batchTask)
  const [schemeMessage,setSchemeMessage]=useState('')
  const switchingScheme=Boolean(schemeMessage)
  const drawingRef=useRef(null)
  const [expandedSchemes,setExpandedSchemes]=useState(true)
  const [schemePreview,setSchemePreview]=useState(null)
  const [schemeOriginal,setSchemeOriginal]=useState(null)
  const [historicalBatch,setHistoricalBatch]=useState(null)
  const [schemeChoice,setSchemeChoice]=useState(null)
  const old=version&&version.revision.id!==data.project.head_id
  const waitingForVersion=Boolean(data.project.head_id&&!version)
  const outcome=version?.job.result
  const programTotalJob=version&&(data.jobs.find(item=>item.kind==='total_formula'&&item.target===version.revision.id)
    ||version.total_formula_job)
  const revisionId=version?.revision.id
  const resultDigest=version?.stage1_assessment?.current?.result_digest
  const staleReview=dialog?.review && (dialog.baseId!==revisionId || dialog.resultDigest!==resultDigest || old || versionSwitching)
  const totalFormulaPath=revisionId ? root+'/revisions/'+revisionId+'/total-formula' : null
  const assistedJob=version&&(data.jobs.find(item=>item.kind==='total_formula_assisted'&&item.target===revisionId)
    ||version.assisted_total_formula_job)
  const programResponse=useTotalResponse(totalFormulaPath, programTotalJob)
  const assistedResponse=useTotalResponse(totalFormulaPath ? totalFormulaPath+'?assisted=true' : null, assistedJob)
  const ranges = new Map((outcome?.claim_ranges||[]).map(row=>[row.claim_id,row]))
  const candidates=useScaffoldCandidates(root,batch,data.jobs)
  const {job,buildingCandidates,proposal,proposals,chosen,candidate}=candidates
  const historicalId=old&&version.revision.batch_id!==batch?.id?version.revision.batch_id:null
  const historical=historicalBatch?.id===historicalId?historicalBatch:null
  const source=historicalId?historical?.batch:batch
  const {sourceChoices,selected,selectMolecule,selectedDraftGroup,selectDraftGroup,pendingDraftGroupRef,
    moleculeCard,setHighlight,returnToSource,choiceById,findingKey,forRevision} =
    useMoleculeTrace(source,historicalId,batch?.id,revisionId)
  useEffect(()=>setSchemeOriginal(null),[batch?.id,revisionId])
  useEffect(()=>{
    if (!historicalId) return
    let active=true
    api(root+'/batches/'+historicalId)
      .then(value=>{
        if (value.id!==historicalId) throw new Error('返回的批次与历史版本不匹配。')
        if (active) setHistoricalBatch({id:historicalId,batch:value})
      })
      .catch(error=>{if (active) setHistoricalBatch({id:historicalId,error:error.message})})
    return ()=>{active=false}
  },[root,historicalId])
  if (versionSwitching) return null
  if(!batch&&!version) return <section className="panel"><Empty title="导入分子开始分析" Icon={FlaskConical}>
    <p>支持 Excel（.xlsx）和 UTF-8 CSV，第一行直接写表头，包含编号（编号 / 分子编号 / ID / No.）和 SMILES 两列。</p>
    <div className="import-guide">
      <div className="import-guide-head">
        <a className="button secondary small" href={template} download="markush-molecules-template.xlsx">
          <Download size={15}/>下载 Excel 模板（.xlsx）
        </a>
      </div>
      <ul className="import-tips">
        <li>第一行直接放表头，不要在表头上方加合并大标题或说明行。</li>
        <li>编号和 SMILES 请填写纯文本值，勿使用 Excel 公式或直接粘贴 ChemDraw 结构图。</li>
        <li>模板已将「编号」列设为文本格式（防止 001 变 1 或 1-2 变日期）；多工作表文件请只保留一张要导入的表。</li>
      </ul>
    </div>
  </Empty></section>
  const savedGroups=version?.revision.data.groups??proposals
  const savedDraft=version?.stage1_draft
  const alreadyUnique=Boolean(savedDraft&&outcome?.exact&&savedGroups.length===1&&hasVariables(savedGroups[0]))
  const schemes=version?.revision.stage===1 ? version?.stage1_schemes : null
  const activeScheme=schemes?.active || (alreadyUnique ? 'unique' : 'grouped')
  const hasUniqueTrack=Boolean(schemes?.unique)
  const hasGroupedTrack=Boolean(schemes?.grouped)
  const groupedReference=old ? version?.grouped_stage1_reference : null
  const chosenScheme=schemeChoice?.revision===revisionId ? schemeChoice?.mode : null
  const viewingGroupedReference=Boolean(old&&groupedReference&&chosenScheme==='grouped')
  const assistedReady=Boolean(assistedResponse?.result?.status==='verified'&&assistedResponse?.result?.draft)
  const showingAssisted=Boolean(old&&assistedReady&&chosenScheme==='assisted')
  const totalFormulaJob=showingAssisted ? assistedJob : programTotalJob
  const response=showingAssisted ? assistedResponse : programResponse
  const total = response?.result
  const assistedQuery=showingAssisted ? '?assisted=true' : ''
  const programTotal=programResponse?.result
  const needsModelFormula=programTotalJob?.status==='failed'||
    (programTotalJob?.status==='done'&&Boolean(programTotal?.model_reason))
  const canRequestModel=Boolean(data.stage1_model_available&&!old&&version?.revision.stage===1&&!version.revision.reviewed_at&&
    !hasUniqueTrack&&outcome?.exact&&outcome.generated_count>1&&needsModelFormula)
  const showAssistedPanel=!groupedReference&&(canRequestModel||Boolean(assistedJob&&(!hasUniqueTrack||!old)))
  const compareFormulas=Boolean((hasUniqueTrack&&hasGroupedTrack)||groupedReference||savedDraft&&
    (savedGroups.length>1||(alreadyUnique&&total?.draft&&!total.equivalent)))
  const previewingTotal=Boolean(old&&!groupedReference&&compareFormulas&&outcome?.exact&&total?.draft&&
    (showingAssisted||chosenScheme==='total'))
  const viewingUnique=old
    ? (previewingTotal||Boolean(groupedReference&&!viewingGroupedReference))
    : (activeScheme==='unique')
  const schemeLabel=viewingUnique||(alreadyUnique&&!compareFormulas)?'单一通式':compareFormulas?'分组通式':undefined
  const previewVersion=viewingGroupedReference ? groupedReference : version
  const chainAiJob=!old&&!previewingTotal&&!viewingGroupedReference&&data.jobs.find(
    item=>item.kind==='linked_chain_ai'&&item.target===previewVersion?.revision.id)
  const chainAiPending=['queued','running'].includes(chainAiJob?.status)
  const groups=previewingTotal?[total.group]:previewVersion?.revision.data.groups??savedGroups
  const draft=previewingTotal?total.draft:previewVersion?.stage1_draft
  const variableCount=groups.filter(hasVariables).length
  const hasAtomVariables=groups.some(group=>atomSiteCount(group))
  const fixedCount=groups.length-variableCount
  const draftGroup=draft&&groups.find(item=>item.name===selectedDraftGroup)
  const row=draftGroup ? source?.records.find(item=>Object.hasOwn(draftGroup.assignments,item.id))
    : sourceChoices.find(item=>item.value===selected)?.record||
      source?.records.find(item=>item.line===initialLine)||source?.records[0]
  const traceRevision=previewVersion?.revision.id
  const {activeTarget,activeHighlight,locateAssignment}=forRevision(row,traceRevision)
  const stage1Structure=!version||version.revision.stage===1
  function onSaved(result,note,position) {
    return commit(result,note,{
      line:row?.line,paperOpen:navigationRef.current?.isPaperOpen()??false,...position,
    })
  }
  // A trace points into the original SMILES. Candidate alignments instead index
  // the canonical SMILES, whose atom order may be completely different.
  const candidateAlignment=activeHighlight?.order==='key'
  const moleculeSmiles=stage1Structure && row?.key && !candidateAlignment ? row.raw||row.key : row?.key
  const group=draftGroup||groups.find(item=>row&&Object.hasOwn(item.assignments,row.id))
  const groupRef=group&&draft?.structures[group.name]
  const editSavedFigures=Boolean(!old&&!viewingGroupedReference&&savedDraft&&version.job.status==='done'&&
    (version.revision.stage!==1||!version.revision.reviewed_at))
  const editTotalFigures=Boolean(editSavedFigures&&total?.draft&&version.can_save_total_formula)
  const editVisibleFigures=previewingTotal ? editTotalFigures : editSavedFigures
  const editLinkedRules=editSavedFigures&&!previewingTotal&&!chainAiPending
  const groupCombos=stage1Structure&&group&&hasVariables(group) ? uniqueCombos(group) : null
  const fixedStructure=stage1Structure&&group&&!hasVariables(group)
  const partialScope=outcome?.scope==='open'
  const retainedStereo=(source?.records||[]).filter(r=>r.warnings?.includes('unspecified_stereo'))
  const report=outcome?.validation
  const findings=outcome?[...outcome.pending,...outcome.issues,...outcome.claim_issues,...(report?.issues||[]),...outcome.unassigned_ids.map(id=>({id,reason:'未分配通式'}))]:
    [...(source?.records||[]).flatMap(item=>item.problems.map(reason=>({id:item.id,line:item.line,reason}))),...proposal.flatMap(item=>chosen(item).pending)]
  const validationIssues=stage1Structure ? report?.issues||[] : []
  const validationRows=stage1Structure ? (report?.abnormal_rows||report?.rows||[]) : []
  const issuesByKey=new Map()
  for (const issue of validationIssues) {
    const key=findingKey(issue)
    if (key==null) continue
    const list=issuesByKey.get(key)
    if (list) list.push(issue)
    else issuesByKey.set(key,[issue])
  }
  const assignmentsByKey=new Map()
  for (const row of validationRows) {
    const key=findingKey(row)
    if (key==null) continue
    const entries=(row.assignments||[]).map(assignment=>({...assignment,id:row.id,line:row.line}))
    if (!entries.length) continue
    const list=assignmentsByKey.get(key)
    if (list) list.push(...entries)
    else assignmentsByKey.set(key,entries)
  }
  const findingsByMolecule=new Map()
  const mergeUnique=(previous,next,identity)=>[...new Map([...(previous||[]),...next].map(value=>[identity(value),value])).values()]
  if (stage1Structure) for (const item of findings) {
    if (!item.id && item.line==null) continue
    const key=findingKey(item)
    if (key==null) continue
    const rowIssues=(issuesByKey.get(key)||[]).filter(issue=>!item.group||!issue.group||item.group===issue.group)
    const rowAssignments=(assignmentsByKey.get(key)||[]).filter(assignment=>!item.group||assignment.group===item.group)
    const previous=findingsByMolecule.get(key)
    findingsByMolecule.set(key,{
      ...(previous||item),
      reasons:[...new Set([...(previous?.reasons||[]),item.reason].filter(Boolean))],
      validationIssues:mergeUnique(previous?.validationIssues,rowIssues,value=>
        JSON.stringify([value.group,value.code,value.sites||[],value.reason])),
      validationAssignments:mergeUnique(previous?.validationAssignments,rowAssignments,value=>
        JSON.stringify([value.group,value.status,value.reason])),
    })
  }
  const displayedFindings=stage1Structure?[...findingsByMolecule.values()]:findings
  const missing=(outcome?.missing_ids||[]).filter(id=>{
    const key=findingKey({id})
    return key!=null&&!findingsByMolecule.has(key)
  })
  const unlocatedReasons=stage1Structure?findings.filter(item=>(item.id||item.line!=null)&&findingKey(item)==null)
    .map(item=>`${item.id?`编号 ${item.id}`:`输入第 ${item.line} 行`}：${item.reason||'待核对'}（无法唯一关联到输入行）`):[]
  const otherReasons=stage1Structure?[...new Set([
    ...findings.filter(item=>!item.id&&item.line==null).map(item=>item.reason),...unlocatedReasons,
  ].filter(Boolean))]:[]
  const issueCount=displayedFindings.length+missing.length
  const stage1ReviewBlock=version?.revision.stage===1 && (!!version.manuscript?.edits || report?.status!=='verified' ||
    (outcome?.alignment && (outcome.alignment.status!=='consistent' ||
      Boolean(outcome.alignment.review_ids?.length || outcome.alignment.unassessed_ids?.length))))
  const canRecheckListed=stage1ReviewBlock&&partialScope&&version.job.status==='done'
  const stage1CoverageBusy=stage1Structure&&['queued','running'].includes(version?.job.status)
  const processingJob=!old&&(buildingCandidates?job:stage1CoverageBusy?
    data.jobs.find(item=>item.id===version.job.id)||version.job:!version&&job?.status==='failed'?job:null)
  const inDrawingView=stage1Structure&&!previewingTotal&&!viewingGroupedReference
  const canDraw=inDrawingView&&!old&&!waitingForVersion&&!version?.revision.reviewed_at&&batch&&
    (!version||version.revision.batch_id===batch.id)
  const savedOutcome=inDrawingView&&!versionSwitching&&version&&version.revision.batch_id===source?.id&&
    version.job.target===revisionId&&outcome
  const drawingSummary=savedOutcome?.drawing_summary
  const scope=savedOutcome?.draft_scope
  const followUp=canDraw&&drawingFollowUp(drawingSummary,savedGroups)
  const hasFindings=!!(findings.length||outcome?.missing_ids.length||outcome?.extras.length)
  const showDifferences=!viewingGroupedReference&&(!stage1Structure||hasFindings||!!version?.delta||!!followUp)
  const showCandidateTools=!stage1Structure||(!version&&!waitingForVersion&&!buildingCandidates)
  function choosePreview(mode, groupName = null) {
    setSchemeChoice({revision:revisionId,mode})
    selectDraftGroup(groupName)
  }
  async function previewStage1Scheme(mode, groupName = null) {
    const targetScheme = mode === 'grouped' ? 'grouped' : 'unique'
    const isAssisted = mode === 'assisted'
    if (old || !version || version.revision.stage !== 1) {
      choosePreview(mode, groupName)
      return
    }
    if (targetScheme === activeScheme && !isAssisted) {
      if (groupName !== undefined) selectDraftGroup(groupName)
      return
    }
    if (switchingScheme || versionSwitching) return
    const target = !isAssisted && schemes?.[targetScheme]
    const response = isAssisted ? assistedResponse : programResponse
    setSchemeMessage('正在读取方案草稿…')
    try {
      await run(async()=>{
        setSchemePreview(await readScheme({root,version,target,response,targetScheme,isAssisted,groupName}))
      })
    } finally { setSchemeMessage('') }
  }
  async function previewDesign(identifier) {
    const job=identifier.startsWith('model-') ? assistedResponse?.id : programResponse?.id
    if (old||!job||switchingScheme||versionSwitching) return
    const path=totalFormulaPath+'/designs/'+encodeURIComponent(identifier)
    setSchemeMessage('正在复核候选的变量与权利要求覆盖范围…')
    try {
      await run(async()=>{
        const candidate=await api(path+'?job_id='+encodeURIComponent(job))
        setSchemePreview({candidate,draft:candidate.draft,title:candidate.title,reason:candidate.blocked,groupName:null,
          body:{expected_head:revisionId},design:{path,body:{job_id:job,preview:candidate.preview}}})
      })
    } finally { setSchemeMessage('') }
  }
  function editDesign(stats) {
    drawingRef.current?.openFormula({name:stats.title,core:stats.cores[0],
      x_sites:stats.x_sites?.[0],atom_choices:stats.atom_choices?.[0]})
  }
  async function adoptScheme() {
    if (!schemePreview || schemePreview.reason || switchingScheme || versionSwitching ||
        old || schemePreview.body.expected_head!==revisionId) return
    const {body,groupName}=schemePreview
    setSchemeMessage('正在采用该方案…')
    try {
      await run(async()=>{
        const design=schemePreview.design
        await api(design?.path||root+'/stage1-scheme/switch',{method:'POST',body:design?.body||body})
        pendingDraftGroupRef.current=groupName
        setSchemeChoice(null)
        selectDraftGroup(groupName)
        // Keep navigation blocked until the workspace has read the adopted head.
        await refresh()
        setSchemePreview(null)
      })
    } finally { setSchemeMessage('') }
  }
  const {openDraftFigure,openGroupFigure,removeFragmentSplit}=draftFigures({
    root,batch,version,old,outcome,totalFormulaJob,showingAssisted,openEditor,saveChange,onSaved,
  })
  async function toggleCombinationLimits(enable,previewId) {
    if (!version || old || batchAction || stage1CoverageBusy || versionSwitching) {
      throw new Error('当前稿正在更新，请核对版本后重新预览。')
    }
    setBatchTask({kind:'limits'})
    try {
      await saveCombinationLimits(root,revisionId,enable,previewId,onSaved)
    } finally { setBatchTask(null) }
  }
  async function changeBatch(action, message) {
    setBatchTask({kind:'scaffolds'})
    try {
      await run(async()=>{
        await api(root+'/batches/'+batch.id+'/'+action,{method:'POST'})
        setDialog(null);await refresh()
      },message)
    } finally { setBatchTask(null) }
  }
  function edit(...args) {
    setDialog(prepareRules(...args))
  }
  function prepareRules(stage, scope, initialGroup, focusMoleculeId, focusedLinked=false) {
    const prior=version?.revision.data
    const initial=prior?copy(prior):{title:'基础 Markush 草稿',scope:'finite',groups:copy(groups),claims:[defaultClaim()],
      case_evidence_ids:[],support_evidence_ids:[],prior_document_ids:[],reason:''}
    if (scope) initial.scope=scope
    delete initial.layering_application
    delete initial.prior_review
    if (!initial.groups.length) initial.groups=[{name:'通式 1',core:candidate,assignments:{},combinations:null}]
    if (stage!==version?.revision.stage) { initial.title=stageName[stage]+'草稿';initial.reason='' }
    const refs=direct?[]:selectedRefs
    initial.case_evidence_ids=[...new Set([...initial.case_evidence_ids,...refs.filter(item=>item.kind==='case').map(item=>item.id)])]
    initial.support_evidence_ids=[...new Set([...initial.support_evidence_ids,...refs.filter(item=>item.kind==='support').map(item=>item.id)])]
    return {stage,initial,initialGroup,focusMoleculeId,focusedLinked,baseId:version?.revision.id||null,batchId:batch.id,records:batch.records}
  }
  const canDirectRepair=Boolean(!chainAiPending&&!old&&version&&version.revision.stage===1&&version.job.status==='done'&&
    !version.revision.reviewed_at&&!previewingTotal&&!viewingGroupedReference)
  const onDecide = canDirectRepair && !versionSwitching && !switchingScheme ? async (action, lines,position)=>{
    if (batchAction) return
    if (draftGroup && row) selectMolecule(row.id,row.line)
    setBatchTask({kind:'assignments',count:lines.length})
    try {
      const result=await api(root+'/revisions/'+revisionId+'/assignment-decisions',{method:'POST',body:{action,lines}})
      const note=action==='lock'?'已锁定 '+lines.length+' 条拆分位置':
        action==='clear'?'已解除 '+lines.length+' 条拆分设置':'已忽略 '+lines.length+' 条历史拆分位置'
      await onSaved(result,note,{action,...position})
    } finally { setBatchTask(null) }
  } : null
  const uniqueGroupById=new Map()
  if (canDirectRepair) {
    for (const item of version.revision.data.groups||[]) {
      for (const id of Object.keys(item.assignments||{})) {
        uniqueGroupById.set(id, uniqueGroupById.has(id) ? null : item)
      }
    }
  }
  function repairGroupFor(item) {
    if (!item.id||!canDirectRepair) return null
    const choice=choiceById.get(item.id)
    if (!choice||choice.record.problems.length) return null
    return uniqueGroupById.get(item.id)||null
  }
  function openLinkedGroup(name) {
    edit(1,undefined,name,undefined,true)
  }
  function openLinkedSuggestions(groupName,id) {
    const initial=copy(version.revision.data)
    const target=initial.groups.find(group=>group.name===groupName)
    if (!target||!Object.hasOwn(target.assignments||{},id)) return
    const assignments=target.assignments
    target.assignments=Object.fromEntries([[id,assignments[id]],...Object.entries(assignments).filter(([number])=>number!==id)])
    setDialog({stage:1,initial,initialGroup:groupName,focusMoleculeId:id,focusedLinked:true,
      baseId:version.revision.id,batchId:batch.id,records:batch.records})
  }
  // Keep the form blocking navigation while the workspace reads the new revision.
  async function submitRules(rules,context=dialog) {
    const result=await saveChange(context.baseId,root+'/revisions',
      {...rules,stage:context.stage,batch_id:context.batchId,parent_id:context.baseId})
    await onSaved(result)
    setDialog(null)
  }
  async function saveLinkedGroup(group,original,repairIds=[]) {
    if (!repairIds.length) return submitRules(withLinkedGroup(group,original))
    const result=await saveChange(dialog.baseId,root+'/revisions/'+dialog.baseId+'/linked-r-splits/save-repair',
      {group,repair_ids:repairIds})
    await onSaved(result)
    setDialog(null)
  }
  function withLinkedGroup(group, original) {
    const groups=dialog.initial.groups.flatMap(item=>item.name===group.name?(original?[group,original]:[group]):[item])
    if (!original) return {...dialog.initial,groups}
    const claims=dialog.initial.claims.map(claim=>claim.groups?.includes(group.name)
      ? {...claim,groups:claim.groups.flatMap(name=>name===group.name?[name,original.name]:[name])}
      : claim)
    return {...dialog.initial,groups,claims,reason:'串联变量采用新通式，无法按指定键型拆分的分子沿用原通式'}
  }
  async function applyChainReport(jobId,selectedIds) {
    const result=await saveChange(revisionId,root+'/revisions/'+revisionId+'/linked-r-splits/apply-ai',
      {job_id:jobId,selected_ids:selectedIds})
    await onSaved(result)
  }
  async function saveChainRepair(groupName,proposedAssignments,repairIds) {
    const target=version?.revision?.data?.groups?.find(item=>item.name===groupName)
    if (!target) throw new Error('未找到对应的通式分组，请刷新后重试。')
    const result=await saveChange(revisionId,root+'/revisions/'+revisionId+'/linked-r-splits/save-repair',{
      group:{...target,assignments:{...target.assignments,...proposedAssignments}},
      repair_ids:repairIds,
    })
    await onSaved(result)
  }
  const groupedFindings=stage1Structure&&version ? groupFindings(
    [...displayedFindings,...missing.map(id=>({id,missingOnly:true}))],
    repairGroupFor,savedDraft) : null
  const coreGroups=groupedFindings?.filter(item=>item.checkCore)||[]
  const parent=version&&data.versions.find(v=>v.id===version.revision.parent_id && v.batch_id===batch?.id && v.stage===1)
  function reviewCore(item) {
    setDialog({coreReview:item,baseId:revisionId})
  }
  function renderFinding(item,index) {
    const {id}=item
    const repairGroup=repairGroupFor(item)
    if (item.missingOnly) return <div key={'missing-'+id} className="list-row"><div><strong>漏覆盖 · {id}</strong></div>
      <button className="text-button" onClick={()=>locateAssignment(id)}>定位</button>
      {repairGroup&&<button type="button" className="text-button"
        onClick={()=>edit(1,undefined,repairGroup.name,id)}>修正取值</button>}</div>
    const linkedIssues=(item.validationIssues||[]).filter(issue=>issue.group===repairGroup?.name)
    const linkedAssignments=(item.validationAssignments||[]).filter(assignment=>assignment.group===repairGroup?.name)
    return <React.Fragment key={index}><div className="list-row finding-row">
     <div><strong>{item.id?'分子 '+item.id:item.line!=null?`输入第 ${item.line} 行`:item.claim_id||item.group||'规则'}</strong>
      <small>{(item.reasons||[item.reason]).map(reason=>issueName[reason]||reason).join('；')}</small></div>
     {(item.id||item.line!=null)&&<><button className="text-button" onClick={()=>locateAssignment(item.id,item.line,item.atoms?.[0])}>定位</button>
       {repairGroup&&<button type="button" className="button primary small"
         onClick={()=>edit(1,undefined,repairGroup.name,item.id)}>修正取值</button>}
       {repairGroup&&<LinkedCutSuggestionButton group={repairGroup} issues={linkedIssues} assignments={linkedAssignments}
         onClick={()=>openLinkedSuggestions(repairGroup.name,item.id)}/>}</>}</div>
    {!!item.validationIssues?.length&&<ul className="input-issue-locations">
      {item.validationIssues.map((issue,detailIndex)=><li key={detailIndex}>
        <strong>{issue.group||'通式'} · {issue.sites?.length?issue.sites.join('、'):'变量位置待核对'}</strong>：{issue.reason}
      </li>)}
    </ul>}
    {(item.core||item.rebuild||item.atoms?.length>1)&&<details className="inline-details">
      <summary>查看失败结构或对齐位置</summary>
      {item.core&&<p>尝试的骨架 <code>{item.core}</code></p>}
      {!!item.fragments?.length&&<div className="chips">{item.fragments.map((part,i)=><code className="chip" key={i}>{part}</code>)}</div>}
      {item.rebuild&&<p>还原所得结构 <code>{item.rebuild}</code></p>}
      {item.atoms?.map((match,i)=><button type="button" key={i} className="text-button" onClick={()=>{
        locateAssignment(item.id,item.line,match)
      }}>查看对齐 {i+1}</button>)}
    </details>}
    </React.Fragment>
  }
  const linkedGroup=dialog?.focusedLinked ? dialog.initial.groups.find(item=>item.name===dialog.initialGroup) : null
  const rowIndex=sourceChoices.findIndex(choice=>choice.record===row)
  const draftCheck=previewingTotal ? total.check : previewVersion?.job.result
  const drawingDisabled=Boolean(batchAction||stage1CoverageBusy||switchingScheme||versionSwitching||
    (!version&&buildingCandidates)||!batch?.records?.length)
  if(direct){
    if(!canDirectRepair||version.revision.batch_id!==batch?.id)
      return <p role="status" className="alert warn">当前基础稿已变更、只读或正在核算，请返回工作步骤核对。</p>
    const context=prepareRules(1,undefined,direct.group)
    return <>
      <RuleEditor {...context} title={direct.title} limitsOnly={mode==='limits'} existingRefs={version.references||[]} candidates={proposal}
        {...{data,root,selectedRefs,openEditor,refresh}} onClose={direct.close}
        onSubmit={rules=>submitRules(rules,context)}/>
      {confirmation}
    </>
  }
  const toolbar=(
        <div className="toolbar">
          {!stage1Structure&&version?.job.status==='done'&&<a className="button secondary small" href={revisionWordUrl(root,version.revision.id)}><Download size={16}/>导出 Word</a>}
          {mode==='rules'&&stage1Structure&&editVisibleFigures&&group&&<button type="button" className="button secondary small" disabled={batchAction||stage1CoverageBusy||switchingScheme}
            onClick={()=>openGroupFigure(group,groupRef?.label||group.name,previewingTotal)}>
            <Pencil size={14}/>{fixedStructure?'编辑固定结构':'修改通式结构'}
          </button>}
          {(!stage1Structure||mode!=='approval'&&!version?.revision.reviewed_at)&&!old&&!previewingTotal&&!viewingGroupedReference&&!waitingForVersion&&(version||!buildingCandidates)&&(
            <button type="button" className="button secondary small" disabled={batchAction||stage1CoverageBusy||switchingScheme}
              onClick={()=>edit(version?.revision.stage||1)}>
              {!(version&&stage1Structure)&&<Pencil size={16}/>}
              {version ? (stage1Structure ? '编辑通式与组合规则' : '编辑规则') : '手动生成草稿'}
            </button>
          )}
          {/* The full manual form also edits saved group assignments and locks.
              Never offer it over an automatic or representative candidate. */}
          {mode==='rules'&&canDraw&&(!version||!drawingMode||drawingMode==='provided')&&<section aria-label="整批手绘">
            <button type="button" className="button secondary small" disabled={drawingDisabled}
              onClick={()=>drawingRef.current?.openBlank()}><Pencil size={15}/>自定义通式并批量提取取代基</button>
          </section>}
        </div>
  )
  return <>
    {historicalId&&!source&&(historical?.error
      ? <div role="alert" className="alert error">历史批次加载失败。{historical.error}</div>
      : <div role="status" className="alert"><Busy>正在读取历史批次…</Busy></div>)}
    {chainAiPending&&<GenerationProgress job={chainAiJob}/>}
    {processingJob&&<GenerationProgress job={processingJob} onRetry={()=>run(async()=>{
      await api(root+'/jobs/'+processingJob.id+'/retry',{method:'POST'});await refresh()
    })}/>}
    {waitingForVersion&&!processingJob&&<div className="alert" role="status"><Busy>正在打开基础稿…</Busy></div>}
    {!version&&!waitingForVersion&&!buildingCandidates&&job?.status==='done'&&!groups.length&&!issueCount&&<div className="alert warn">
      暂未生成基础稿，请查看下方待确认项。
    </div>}
    {stage1Structure&&version?.job.status==='failed'&&<div className="alert error">
      <span>{version.job.error||'基础稿核算失败。'}</span>
      {!old&&<button type="button" className="button secondary small" onClick={()=>run(async()=>{
        await api(root+'/jobs/'+version.job.id+'/retry',{method:'POST'}); await refresh()
      })}>重试核算</button>}
    </div>}
    {!stage1Structure&&!!retainedStereo.length&&<div className="alert warn">
      提示：{retainedStereo.length} 个分子未标明手性/顺反构型，已按原样纳入。
    </div>}
    {stage1Structure&&partialScope&&<div className="alert warn">当前只核算草稿已列的组合。请核对这些组合是否就是基础稿的全部范围。</div>}
    {stage1Structure ? mode!=='assignments'&&<Stage1Overview records={source?.records} {...{variableCount,fixedCount,hasAtomVariables}}
      check={draftCheck} alignment={previewingTotal?total.alignment:draftCheck?.alignment} preview={!inDrawingView}
      limitsEnabled={!previewingTotal&&previewVersion?.revision.data.write_combination_limits}
      issues={showDifferences&&inDrawingView?issueCount:0} otherReasons={showDifferences&&inDrawingView?otherReasons.length:0}
      stereoCount={retainedStereo.length} showStereo={()=>{
        const next=retainedStereo.find(r=>r.line>row?.line) || retainedStereo[0]
        selectMolecule(next.id,next.line)
        moleculeCard.current?.scrollIntoView({block:'nearest'})
      }}
      showIssues={()=>differencesRef.current?.focus()}
      showChecks={draft&&(()=>navigationRef.current?.showChecks())}
      showScope={draft&&draftCheck?.draft_scope&&(()=>navigationRef.current?.showScope())}
      showDocument={draft&&(()=>navigationRef.current?.showDocument())}
      drawing={drawingSummary&&<div className="saved-drawing">
        <DrawingSummary summary={drawingSummary} saved/>
        {followUp&&<strong>{followUp.text}</strong>}
      </div>}/>
    : <div className="stats-grid">
      <div className="stat"><div><span>输入分子</span><Atom size={18}/></div><strong>{source?.records.length??'—'}</strong><small>{source?.records.filter(r=>r.problems.length).length||0} 条导入待确认</small></div>
      <div className="stat"><div><span>{hasAtomVariables?'带变量的通式':version?'带 R 位的通式':'带 R 位的候选通式'}</span><Layers size={18}/></div><strong>{variableCount}</strong><small>另有 {fixedCount} 个固定结构</small></div>
        <div className="stat"><div><span>漏覆盖</span><CircleAlert size={18}/></div><strong>{outcome?.missing_ids.length??'—'}</strong><small>{outcome?.complete?'完整枚举':'待完整核算'}</small></div>
        <div className="stat"><div><span>额外覆盖</span><FlaskConical size={18}/></div><strong>{outcome?.extras.length??'—'}</strong><small>{outcome?.exact?'精确覆盖':'相对于导入分子'}</small></div>
    </div>}
    {schemePreview&&!old&&schemePreview.body.expected_head===revisionId&&
      <SchemePreview {...{schemePreview,schemeMessage,versionSwitching,chainAiPending,batchAction,
        source,version,root,totalFormulaPath,setSchemePreview,adoptScheme}}/>}
    {schemeOriginal&&<Modal title={schemeOriginal.title+'原图'} wide onClose={()=>setSchemeOriginal(null)}>
      <div className="scheme-original">
        <Mol smiles={schemeOriginal.group.core} atoms={schemeOriginal.atoms} monochrome xSites={schemeOriginal.group.x_sites ?? (schemeOriginal.group.x1 ? 1 : 0)} alt={schemeOriginal.title+'结构图'}/>
      </div>
    </Modal>}
    {mode==='rules'&&stage1Structure&&version&&outcome&&showAssistedPanel&&(old||!assistedResponse?.result?.designs?.length)&&
      <AssistedFormulaControls key={revisionId+':assisted'} root={root} path={totalFormulaPath}
        available={canRequestModel} job={assistedJob} response={assistedResponse} selected={showingAssisted}
        reason={programTotal?.model_reason}
        canViewLocal={Boolean(programResponse?.result?.draft)} onPreview={previewStage1Scheme} refresh={refresh}/>}
    {stage1Structure&&!old&&!!version?.structure_locks?.length&&
      <p className="notice">已锁定 {version.structure_locks.length} 处骨架{!version.revision.reviewed_at&&(drawingMode?'，可在「通式设计」中管理骨架锁':'，可在「自定义通式并批量提取取代基」查看或解除')}。</p>}
    {mode==='rules'&&stage1Structure&&!old&&assistedResponse?.result?.designs?.length>0&&
      <ModelDesignChoices result={assistedResponse.result} onPreview={previewDesign}
        disabled={switchingScheme||versionSwitching} onEdit={canDraw&&!batchAction&&!stage1CoverageBusy?editDesign:null}/>}
    <section className="panel workspace-panel" aria-label="结构与权利要求">
      {/* Incoming comparisons can replace the toolbar while the user is drawing. */}
      {canDraw&&<ProjectDrawing mode={drawingMode} resumeActor={actor} {...{root,batch,version,drawingRef,openEditor}} onSaved={result=>onSaved(result)}
        autoAdvice={data.chain_ai_auto} initialFormula={followUp?.formula} disabled={drawingDisabled}/>}
      {batchTask?.kind==='scaffolds'&&<ActionStatus floating>正在提交骨架生成任务…</ActionStatus>}
      {batchTask?.kind==='assignments'&&<ActionStatus floating>正在更新 {batchTask.count} 条分子拆分结果…</ActionStatus>}
      {switchingScheme&&!schemePreview&&<ActionStatus floating>{schemeMessage}</ActionStatus>}
      {stage1Structure&&mode==='rules'&&!old&&(!version||!outcome)&&
        <p className="notice" role="status">{formulaStatus(version)}</p>}
      {stage1Structure&&mode==='rules'&&version&&outcome ? <TotalFormulaComparison actions={!old&&!previewingTotal&&!viewingGroupedReference?
        <details key="scheme-actions" className="v2-replace"><summary>高级设置</summary>{toolbar}</details>:toolbar} key={batch?.id||project}
      expanded={expandedSchemes} setExpanded={setExpandedSchemes}
      {...{root,version,refresh,viewingUnique,outcome,alreadyUnique,groupedReference,schemes}}
      switchingScheme={switchingScheme||versionSwitching}
      result={total} loadError={response?.error} inputCount={source?.records.length}
      records={source?.records}
      job={totalFormulaJob} current={!old} compact={!compareFormulas}
      thumbnail={!showingAssisted&&programTotalJob?.status==='done'&&version.total_formula_job?.id===programTotalJob.id
        ? version.total_formula_job.thumbnail : null}
      onSwitchScheme={previewStage1Scheme} onDesignPreview={previewDesign}
      onDesignEdit={canDraw&&!batchAction&&!stage1CoverageBusy?editDesign:null}
      model={data.stage1_model_available&&!old} modelBusy={['running','queued'].includes(assistedJob?.status)}
      onViewOriginal={setSchemeOriginal}/>
      : <div className="panel-head"><div><h2>{!stage1Structure?'结构与权利要求':mode==='approval'?'待核对内容':mode==='assignments'?'原始分子与切分位置':'通式与分子'}</h2>
        <p>{version?.revision.title||'候选通式与实际取代组合'}</p></div>{toolbar}</div>}
      <div className={'structure-columns'+(draft?' with-draft-document':stage1Structure?' candidate-structures':'')}>
        <div className="structure-card" ref={moleculeCard}><div className="card-heading">
          <div className="structure-title"><h3>原始分子</h3>
          {stage1Structure&&moleculeSmiles&&<button type="button" className="structure-zoom"
            aria-label="放大原始分子" title="放大原始分子" aria-haspopup="dialog"
            onClick={()=>setSchemeOriginal({group:{core:moleculeSmiles},atoms:activeHighlight?.atoms,title:'分子 '+(row?.id||row.line)+' '})}>
            <ZoomIn size={16}/></button>}</div>
          {activeTarget&&
            <button type="button" className="text-button" data-return-to-source onClick={returnToSource}>返回{activeTarget.originLabel}</button>}
          <div className="molecule-picker">
          {stage1Structure&&sourceChoices.length>1&&<button type="button" aria-label="上一分子" disabled={rowIndex<=0}
            onClick={()=>selectMolecule(sourceChoices[rowIndex-1].value)}><ChevronLeft size={16}/></button>}
          <select aria-label="选择分子" value={sourceChoices[rowIndex]?.value||''}
            onChange={e=>selectMolecule(e.target.value)}>
            {!row&&<option value="">选择编号</option>}
            {sourceChoices.map(({record:r,value})=><option key={r.line} value={value}>
              编号 {r.id||'缺失'}{value!==r.id&&` · 第 ${r.line} 行`}
            </option>)}
          </select>
          {stage1Structure&&sourceChoices.length>1&&<button type="button" aria-label="下一分子"
            disabled={rowIndex<0||rowIndex>=sourceChoices.length-1}
            onClick={()=>selectMolecule(sourceChoices[rowIndex+1].value)}><ChevronRight size={16}/></button>}
          </div></div>
          <Mol smiles={moleculeSmiles} atoms={activeHighlight?.atoms} monochrome alt={'分子 '+(row?.id||'')}/>
          {candidateAlignment&&<button type="button" className="text-button" onClick={()=>setHighlight(null)}>清除对齐高亮</button>}
          {stage1Structure ? row?.raw&&<details className="structure-smiles">
            <summary>原始 SMILES</summary><code className="smiles">{row.raw}</code>
          </details> : <code className="smiles">{row?.raw||'—'}</code>}
          {row?.problems.map(p=><Badge key={p} tone="warn">{issueName[p]||p}</Badge>)}
          {row?.warnings?.includes('unspecified_stereo')&&<Badge tone="warn">未标手性/顺反</Badge>}
          {row&&stage1Structure&&previewVersion?.revision?.id&&!previewingTotal&&
            <InputAssignmentTrace key={previewVersion.revision.id+':'+row.line} line={row.line}
              path={root+'/revisions/'+previewVersion.revision.id+'/input-traces/'+row.line}
              refreshKey={previewVersion.job?.status}
              onDecide={onDecide} busy={batchAction}
              locate={activeTarget}
              onHighlight={atoms=>setHighlight(atoms?.length ? {atoms,order:'raw',line:row.line,revisionId:traceRevision} : null)}
              activeAtoms={candidateAlignment?null:activeHighlight?.atoms}/>}
          {row&&stage1Structure&&version&&!previewingTotal&&!viewingGroupedReference&&
            <AssignmentDecisions key={revisionId} {...{version,onDecide,decision}} busy={batchAction} onLocate={locateAssignment}/>}
        </div>
        <div className="structure-card"><div className="card-heading">
          <div className="structure-title"><h3>{fixedStructure?'固定结构':atomSiteCount(group)?'通式与变量':'通式与 R 位'}</h3>
          {stage1Structure&&group&&(!alreadyUnique||compareFormulas)&&<button type="button" className="structure-zoom"
            aria-label="放大当前结构" title="放大当前结构" aria-haspopup="dialog"
            onClick={()=>setSchemeOriginal({group,title:groupRef?.label||group.name})}>
            <ZoomIn size={16}/></button>}</div>{group&&<Badge>{groupRef?.label||group.name}</Badge>}</div>
          {group ? <><Mol smiles={group.core} xSites={atomSiteCount(group)} monochrome alt={fixedStructure?'固定结构':'通式骨架'}
            onEdit={editVisibleFigures ? ()=>openGroupFigure(group,groupRef?.label||group.name,previewingTotal) : undefined}
            editLabel="编辑当前通式或固定结构"/>
            {stage1Structure ? <>
              <details className="structure-smiles">
                <summary>{fixedStructure?'结构 SMILES':'骨架 SMILES'}</summary><code className="smiles">{group.core}</code>
              </details>
              {groupCombos&&<FormulaSubstituents key={JSON.stringify([group.name,row?.id])} combinations={groupCombos}
                hasAtoms={Boolean(atomSiteCount(group))} assignment={group.assignments[row?.id]} moleculeId={row?.id} draftFragments={draft?.fragments} siteLabels={groupRef?.site_labels}/>}
            </> : <>
              <code className="smiles">{group.core}</code>
              <div className="chips">{group.assignments[row?.id]?.map((fragment,i)=><span className="chip fragment" key={i}>{fragment}</span>)}</div>
            </>}
          </> : <p className="muted">当前分子尚未分配通式。</p>}
        </div>
        {!draft&&(!stage1Structure||version)&&<div className="structure-card draft-preview"><div className="card-heading"><h3>权利要求草稿</h3><FileText size={17}/></div>
          {version ? <>
            <div className="version-meta"><Badge tone={outcome?.exact?'good':outcome?.complete?'':'warn'}>{outcome?.exact?
              '精确覆盖':partialScope?'部分核算':outcome?.complete?'已核算':version.job.progress}</Badge>
            </div>
            {version.claims.map(claim=>{
              const range=ranges.get(claim.id)
              const relation={independent:'独立项',subset:'母项的真子集',equal:'与母项范围相同',
                outside_parent:'超出母项',empty:'空范围',partial:'待人工核对'}[range?.relation]
              return <div key={claim.id} className="claim-preview"><Badge>{claim.id}</Badge>
                <div>
                  {claim.title&&<strong>{claim.title}</strong>}
                  <p>{claim.lead}，适用通式 {claim.groups.join('、')}。{claim.text}</p>
                  {range&&version.revision.stage>=2&&<small className="claim-scope">{range.complete?'':'部分核算 · '}{range.structure_count} 个结构 · {relation}</small>}
                </div>
              </div>
            })}
          </> : <><p>生成和核算完成后，在这里查看基础稿。</p>
            <div className="draft-placeholder"><i/><i/><i/></div></>}
        </div>}
      </div>
      {draft&&<Stage1ClaimPreview paperOpen={decision?.paperOpen} foldPaper={mode==='approval'||mode==='assignments'||(mode==='rules'&&stage1Structure&&!!outcome)} initialPanel={mode==='approval'?'checks':mode==='assignments'?'trace':null} navigationRef={navigationRef} key={previewVersion.revision.id+':'+(showingAssisted?'assisted':previewingTotal?'total':'saved')}
        {...{draft,source}} version={previewVersion} outcome={previewVersion.job.result}
        selectedGroup={group?.name} onSelectGroup={selectDraftGroup} onLocate={locateAssignment}
        onEditFigure={editVisibleFigures ? (item,fragment,location,initialMode)=>openDraftFigure(item,fragment,previewingTotal,location,initialMode) : undefined}
        onEditLinked={editLinkedRules ? openLinkedGroup : undefined}
        coreGroups={coreGroups} onReviewCore={reviewCore}
        continuationPath={!showingAssisted&&!previewingTotal&&!viewingGroupedReference&&!versionSwitching&&version?.can_continue_scope
          ? root+'/revisions/'+revisionId+'/scope/continue' : null}
        onScopeRefresh={refresh}
        limitsPath={root+'/revisions/'+revisionId+'/combination-limits'}
        onToggleLimits={editLinkedRules&&!version?.revision.reviewed_at&&variableCount>0 ? toggleCombinationLimits : undefined}
        limitsBusy={batchAction||stage1CoverageBusy}
        limitsEnabled={Boolean(previewVersion?.revision?.data?.write_combination_limits)}
        issueCount={stage1Structure&&!previewingTotal&&!viewingGroupedReference ? issueCount : 0}
        linkedSplitPath={editLinkedRules ? root+'/revisions/'+previewVersion.revision.id+'/linked-r-splits' : null}
        chainAiJob={chainAiJob}
        chainReport={previewingTotal||viewingGroupedReference?null:previewVersion?.linked_chain_report}
        onApplyChain={editLinkedRules&&!version.revision.reviewed_at?applyChainReport:undefined}
        onSaveChainRepair={editLinkedRules&&!version.revision.reviewed_at?saveChainRepair:undefined}
        onRemoveSplit={!previewingTotal&&editSavedFigures ? removeFragmentSplit : undefined}
        schemeLabel={schemeLabel}
        comparing={compareFormulas}
        totalCheck={previewingTotal?total.check:null}
        alignment={previewingTotal?total.alignment:previewVersion.job.result?.alignment}
        wordPath={previewingTotal?totalFormulaPath+'/word'+assistedQuery:
          root+'/revisions/'+previewVersion.revision.id+'/word'+(previewVersion.automatic_grouping?'?grouped_preview=true':'')}/>}
      {!viewingGroupedReference&&version?.references.length>0&&<details className="inline-details revision-evidence">
        <summary>引用与本案依据 · {version.references.length} 条</summary>
        {version.references.map(ref=><div className="list-row" key={ref.id}><div>
          <strong>{ref.title} · {ref.label}</strong>
          <small>{kindName[ref.kind] || '历史引用'}</small></div>
          {ref.document_id&&<a href={fileUrl(project,ref.document_id,ref.page)} target="_blank" rel="noreferrer">原件第 {ref.page} 页</a>}
        </div>)}
        {version.revision.data.reason&&<p>修改理由 · {version.revision.data.reason}</p>}
      </details>}
      {mode==='approval' && version && !old && !previewingTotal && !viewingGroupedReference && !chainAiPending && <div className="panel-bottom pj-confirm">
        {version.revision.reviewed_at ? <Badge tone={stage1ReviewBlock||version.revision.reviewed_with_differences?'warn':'good'}>{version.revision.reviewed_with_differences
          ?reviewLabel(version.revision,outcome):stage1ReviewBlock?'已审核 · 差异待核对':version.revision.reviewed_locally?'本机已确认':'IP 已确认'}</Badge> : !reviewable ? <span className="muted">由项目审核人确认本版本。</span> : <>
          {stage1ReviewBlock&&<span className="muted">{version.job.status==='done'?'确认后仍会保留待核对标记。':'核算完成后可确认本版本。'}</span>}
          {!stage1ReviewBlock&&savedDraft?.text_audit?.ok===false&&<span className="muted">当前有成文待核对项，可核对或带差异确认继续。</span>}
          {canRecheckListed&&<button type="button" className="button secondary small" onClick={()=>edit(1,'finite')}>按已列组合重算</button>}
          <button className="button secondary small"
            disabled={versionSwitching||version.job.status!=='done'||
              (version.revision.stage===2&&outcome?.scope==='finite'&&(!outcome.complete||outcome.claim_issues.length>0||outcome.missing_ids.length>0))}
            onClick={()=>setDialog({review:true,baseId:revisionId,resultDigest,
              differences:version.revision.stage===1&&(stage1ReviewBlock||savedDraft?.text_audit?.ok===false)})}>
            <Check size={16}/>{version.revision.stage===1&&(stage1ReviewBlock||savedDraft?.text_audit?.ok===false)?'带差异确认':'确认本版本'}</button>
        </>}
        {reviewable&&version.revision.reviewed_at&&version.revision.stage===1&&<>
          <button type="button" className="button primary small" disabled={!onLayering} onClick={onLayering}
            aria-describedby={onLayering?undefined:'layering-development-notice'}>
            进入分层撰写<ArrowRight size={15}/>
          </button>
          {!onLayering&&<span className="muted layering-development-notice" id="layering-development-notice">当前账号未开放案例分层。</span>}
        </>}
      </div>}
    </section>
    {(showDifferences||showCandidateTools)&&<div className={showDifferences&&showCandidateTools?'two-col lower-panels':'lower-panels'}>
      {showDifferences&&<section className="panel" ref={differencesRef} tabIndex={-1}><div className="panel-head"><div>
        <h2>{groupedFindings?'分子归类与覆盖核对':'待确认与覆盖差异'}</h2>
      </div>
        <Badge tone={findings.length||missing.length?'warn':scope?'':'good'}>
          {stage1Structure&&issueCount ? `${issueCount} 条分子待核对` : scope&&!otherReasons.length
            ? '分子分组无差异' : `${issueCount||otherReasons.length} 项待确认`}
        </Badge></div>
        {followUp&&<div className="list-row"><span>{followUp.text}</span>
          <button type="button" className="text-button" disabled={drawingDisabled}
            onClick={()=>drawingRef.current?.openBlank()}>返回手绘继续核对</button></div>}
        {job && ['queued','running'].includes(job.status)&&!version&&<div className="panel-padding"><Busy>{job.progress}</Busy></div>}
        {!hasFindings&&!scope&&<Empty title="暂无差异或待确认项" Icon={Check}/>}
        {hasFindings&&<div className="findings">
            {groupedFindings ? groupedFindings.map(item=>
              <FindingGroup key={revisionId+item.key} item={item} onLinked={openLinkedGroup} onCore={reviewCore}
                onRules={name=>edit(1,undefined,name)} renderRow={renderFinding}/>) :
              <>{displayedFindings.map(renderFinding)}{missing.map(id=>renderFinding({id,missingOnly:true}))}</>}
            {otherReasons.length>0&&<details className="inline-details"><summary>条款与通式核对原因</summary>
              <ul>{otherReasons.map(reason=><li key={reason}>{issueName[reason]||reason}</li>)}</ul>
            </details>}
            {outcome?.extras.map(item=><details key={item.smiles} className="inline-details"><summary>额外覆盖 · {item.group}</summary>
              <Mol smiles={item.smiles} compact monochrome/><code>{item.smiles}</code><p>{item.fragments.join(' | ')}</p></details>)}
          </div>}
        {version?.delta&&<div className="panel-padding"><div className="chips"><Badge>保留 {version.delta.retained_ids.length}</Badge>
          <Badge>新增 {version.delta.added_structures.length}</Badge><Badge tone="warn">移除 {version.delta.removed_structures.length}</Badge></div>
          {!!version.delta.excluded_ids.length&&(stage1Structure
            ? <details className="inline-details"><summary>排除输入编号（{version.delta.excluded_ids.length}）</summary>
              <p>{version.delta.excluded_ids.join('、')}</p></details>
            : <p>排除输入编号 {version.delta.excluded_ids.join('、')}</p>)}</div>}
      </section>}
      {showCandidateTools&&<ScaffoldPanel {...{candidates,project,batch,version,outcome,old,waitingForVersion,
        batchAction,changeBatch,selectMolecule,openEditor,run,refresh}}/>}
    </div>}
    {confirmation}
    {dialog?.coreReview&&dialog.baseId===revisionId&&canDirectRepair&&<CoreReview
      item={dialog.coreReview} parentPath={parent?root+'/revisions/'+parent.id:null}
      onClose={()=>setDialog(null)} onRestore={onRestore}
      onEdit={item=>openGroupFigure(item,savedDraft.structures[item.name]?.label||item.name,false)}/>}
    {linkedGroup&&<LinkedRDialog group={linkedGroup} splitPath={root+'/revisions/'+dialog.baseId+'/linked-r-splits'}
      hasClaimRestrictions={dialog.initial.claims.some(claim=>Object.hasOwn(claim.combinations||{},linkedGroup.name))}
      openEditor={openEditor}
      onClose={()=>setDialog(null)} onSave={saveLinkedGroup}
      onFullRules={group=>setDialog({...dialog,initial:withLinkedGroup(group),focusedLinked:false})}/>}
    {dialog?.initial&&!linkedGroup&&<RuleEditor initial={dialog.initial} initialGroup={dialog.initialGroup} focusMoleculeId={dialog.focusMoleculeId} stage={dialog.stage}
      firstDraft={!dialog.baseId&&dialog.stage===1} batchId={dialog.batchId} records={dialog.records}
      existingRefs={version?.references||[]} candidates={proposal} {...{data,root,selectedRefs,openEditor,refresh}} onClose={()=>setDialog(null)}
      onSubmit={submitRules}/>}
    {dialog?.review&&<RevisionReview {...{dialog,setDialog,staleReview,version,root,run,refresh,
      onLayering,afterReview,source,outcome,report,savedDraft,retainedStereo}}/>}
  </>
}

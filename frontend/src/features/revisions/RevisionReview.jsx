import {versionNumber} from './VersionRecord'
import { missingLabel } from '../../app/workspaceStatus'
import React,{useEffect,useState} from 'react'
import { api } from '../../services/api'
import { Modal, Field } from '../../components/WorkbenchUi'
import { scopeWarnings } from './DraftOverview'

export function RevisionReview({versions,dialog,setDialog,staleReview,version,root,run,refresh,onLayering,afterReview,
  source,outcome,report,savedDraft,retainedStereo}) {
  const checkStereo=version?.revision.stage===1&&retainedStereo.length>0&&!staleReview
  const [stereo,setStereo]=useState(null)
  useEffect(()=>{
    if(!checkStereo)return
    const controller=new AbortController()
    api(root+'/revisions/'+dialog.baseId+'/workspace/variables',{signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setStereo({
        skipped:data.counts.skipped,generation:data.stereo_preference.generation,
      })})
      .catch(e=>{if(!controller.signal.aborted)setStereo({error:e.message})})
    return ()=>controller.abort()
  },[checkStereo,root,dialog.baseId])
  const waiting=checkStereo&&(!stereo||!!stereo.error)
  const remaining=retainedStereo.length-(stereo?.skipped||0)
  const destination=afterReview?'现有技术对照':version?.revision.stage===1&&onLayering?'分层撰写':''
  return <Modal title={dialog.differences?'带差异确认基础稿':'记录人工复核'} pending={dialog.saving&&'正在记录复核结果…'} onClose={()=>{if (!dialog.saving) setDialog(null)}}><form className="dialog-form" onSubmit={e=>{
    e.preventDefault()
    if (dialog.saving||staleReview||waiting) return
    const form=new FormData(e.currentTarget)
    const note=form.get('note')
    const acknowledge_differences=Boolean(dialog.differences && form.get('acknowledge_differences'))
    setDialog({...dialog,saving:true,error:null})
    run(async()=>{
      try {
        await api(root+'/revisions/'+dialog.baseId+'/review',{method:'POST',
          body:{note,acknowledge_differences,expected_result_digest:dialog.resultDigest,manuscript_serial:dialog.serial,stereo_generation:stereo?.generation}})
      } catch (error) {
        setDialog({...dialog,error:error.message})
        throw error
      }
      setDialog(null)
      const updated=await refresh()
      if(updated?.project.head_id!==dialog.baseId)return
      if(afterReview){
        afterReview()
      }else if(version.revision.stage===1&&onLayering)onLayering()
    },acknowledge_differences?'已记录人工复核，差异仍待核对。':destination?'已确认版本，正在进入'+destination+'。':'已记录人工复核。')}}>
    {staleReview?<div className="alert warn" role="alert">版本或核验依据已更新，请关闭窗口后重新核对。</div>:
      dialog.error&&<div className="alert error" role="alert">{dialog.error}</div>}
    {!staleReview&&<p>本次仅确认{versionNumber(versions,dialog.baseId)}的{['','系统基础稿（不含人工正文）','分层稿','现有技术修订稿'][version.revision.stage]}。专利判断仍需单独复核。</p>}
    {!staleReview&&dialog.differences&&<div className="alert warn review-differences" role="status">
      <strong>整稿还原 {outcome?.verified_ids?.length??0} / {source?.records.length??'—'}</strong>
      {!!outcome?.missing_ids?.length&&<span>按已列搭配核对 · {missingLabel(outcome.missing_ids,outcome.drawing_summary)}</span>}
      {!!outcome?.extras?.length&&<span>已列搭配额外覆盖 {outcome.extras.length} 个结构</span>}
      {!!report?.issues.length&&<span>变量和片段有 {report.issues.length} 项待核对</span>}
      {outcome?.alignment&&(outcome.alignment.status!=='consistent'||!!outcome.alignment.review_ids?.length||
        !!outcome.alignment.unassessed_ids?.length)&&<span>取代基连接位置待确认</span>}
      {savedDraft?.text_audit?.ok===false&&<span>正文表述待核对</span>}
      {!!version.manuscript?.edits&&<strong>另有 {version.manuscript.edits} 段人工文字。本次只确认系统基础稿，人工文字仍需复核。</strong>}
      <span>按系统正文核对 · {scopeWarnings(outcome?.draft_scope,outcome?.drawing_summary)||(outcome?.draft_scope?'已核完':'未核验')}</span>
      <p>确认后本版不能直接续算或修改组合限定，差异仍保留。也可取消确认，直接导出待核对稿。</p>
    </div>}
    {!staleReview&&!dialog.differences&&version?.revision.stage===1&&<p>请确认本版通式、取代基分配和权利要求覆盖范围符合撰写意图。确认后如需调整，请另存新版本。</p>}
    {dialog.differences&&<label className="check-inline">
      <input type="checkbox" name="acknowledge_differences" required/>
      <span>已知悉以上差异，继续确认本版本</span>
    </label>}
    {waiting&&<p role="status">{stereo?.error||'正在核对本批构型提醒…'}</p>}
    {stereo?.skipped>0&&<p>本批已跳过构型提醒 {stereo.skipped} 条，原始构型仍为未指定。</p>}
    {!waiting&&remaining>0&&<p>本版有 {remaining} 个分子未标明手性/顺反构型，已按原样纳入，请核对后确认。</p>}
    <Field label={version?.revision.stage===3?'复核依据或处理结论':'复核说明（选填）'}><textarea name="note" rows={4} required={version?.revision.stage===3}/></Field>
  <button className="button primary" disabled={staleReview||dialog.saving||waiting}>{dialog.saving?'正在确认…':destination?'确认并进入'+destination:'确认版本'}</button></form></Modal>
}

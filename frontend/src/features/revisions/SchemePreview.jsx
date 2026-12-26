import React from 'react'
import { api } from '../../services/api'
import { Modal } from '../../components/WorkbenchUi'
import Stage1ClaimPreview from '../claims/ClaimPreview'

export async function readScheme({root,version,target,response,targetScheme,isAssisted,groupName}) {
  const revisionId=version.revision.id
  const saved = target ? await api(root+'/revisions/'+target.revision_id+'?preview_only=true') : null
  const candidate = saved ? null : response?.result
  const draft = saved?.stage1_draft || candidate?.draft
  if (!draft) throw new Error('该方案尚未生成草稿，请刷新后再查看。')
  const reason = saved
    ? (saved.job.status!=='done' ? '目标草稿尚未完成核算。' : '')
    : !version.can_save_total_formula ? '当前稿含自定义限定，请先核对适用范围。'
    : candidate.needs_update ? '请按当前规则重新核对连接位置。'
    : candidate.model_reason==='position_review'||candidate.alignment?.status!=='consistent'||
        Boolean(candidate.alignment?.review_ids?.length||candidate.alignment?.unassessed_ids?.length)
      ? '连接位置尚未核对通过。'
    : !draft.text_audit?.ok ? '正文仍有待核对项。' : ''
  return {saved,candidate,draft,reason,groupName,
    title:targetScheme==='grouped'?'分组通式':isAssisted?'模型单一通式':'单一通式',
    body:{scheme:targetScheme, assisted:isAssisted, recreate:isAssisted, expected_head:revisionId,
      ...(saved ? {expected_target:saved.revision.id} : {expected_job:response.id})}}
}

export function SchemePreview({schemePreview,schemeMessage,versionSwitching,chainAiPending,batchAction,
  source,version,root,totalFormulaPath,setSchemePreview,adoptScheme}) {
  const switchingScheme=Boolean(schemeMessage)
  return <Modal
    title={schemePreview.title+'预览'} wide pending={schemeMessage} onClose={()=>{if (!switchingScheme) setSchemePreview(null)}}>
    <div className="scheme-decision">
      <div>
        <strong>当前稿保持不变</strong>
        <p>{schemePreview.reason || (chainAiPending?'AI 辅助归类结束后可采用为当前草稿。':schemePreview.saved
          ? '采用后将回到该方案上次保存的版本，并将它设为全组当前稿。'
          : '采用后生成全组当前稿，仍需单独确认基础稿。')}</p>
      </div>
      <button type="button" className="button primary small"
        disabled={Boolean(schemePreview.reason)||switchingScheme||versionSwitching||batchAction||chainAiPending}
        onClick={adoptScheme}>{switchingScheme?'正在采用…':'采用为当前草稿'}</button>
    </div>
    <Stage1ClaimPreview draft={schemePreview.draft} source={source} version={schemePreview.saved||version}
      totalCheck={schemePreview.candidate?.check} outcome={schemePreview.saved?.job.result}
      alignment={schemePreview.candidate?.alignment||schemePreview.saved?.job.result?.alignment}
      wordPath={schemePreview.design ? null : schemePreview.saved ? root+'/revisions/'+schemePreview.saved.revision.id+'/word'
        : totalFormulaPath+'/word'+(schemePreview.body.assisted?'?assisted=true':'')}/>
  </Modal>
}

import { useState } from 'react'
import { api } from '../../services/api'
import { readScheme } from '../revisions/SchemePreview'

export function useSchemeAdoption({
  root, version, old, versionSwitching, schemes, activeScheme, programResponse, assistedResponse,
  totalFormulaPath, selectDraftGroup, pendingDraftGroupRef, run, refresh,
}) {
  const revisionId = version?.revision.id
  const [schemeMessage,setSchemeMessage]=useState('')
  const switchingScheme=Boolean(schemeMessage)
  const [schemePreview,setSchemePreview]=useState(null)
  const [schemeChoice,setSchemeChoice]=useState(null)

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

  return {
    schemeChoice, schemePreview, setSchemePreview, schemeMessage, switchingScheme,
    previewStage1Scheme, previewDesign, adoptScheme,
  }
}

import React, { useId, useState } from 'react'
import { Busy, Field, Modal, Mol } from '../../../components/WorkbenchUi'
import { useLinkedRSites, LinkedRGuide, splitCombo, fragmentOwners, belongsToLinkedSites, LinkedRCombo, linkedROptions } from './LinkedRSites'
import { LinkedRBatch } from './LinkedPositionBatch'
import { LinkedChainBatch } from './LinkedChainBatch'

export function LinkedRDialog({group, splitPath, hasClaimRestrictions, openEditor=null, onClose, onSave, onFullRules}) {
  const [draft,setDraft]=useState(group)
  const [adopted,setAdopted]=useState({})
  const [held,setHeld]=useState([])
  const repairIds=Object.keys(adopted).filter(id=>adopted[id]===draft.assignments[id])
  const [tab,setTab]=useState(splitPath ? 'position' : 'manual')
  const [batchMessage,setBatchMessage]=useState('')
  const batchBusy=Boolean(batchMessage)
  const [stagedCuts,setStagedCuts]=useState({})
  const staged=React.useMemo(()=>Object.fromEntries(Object.entries(stagedCuts)
    .filter(([id,entry])=>entry.base===draft.assignments[id])),[stagedCuts,draft.assignments])
  const incomplete=Object.keys(staged).length>0
  const [allowed,setAllowed]=useState(false)
  const [selected,setSelected]=useState(null)
  const [anchor,setAnchor]=useState(null)
  const [saving,setSaving]=useState(false)
  const [error,setError]=useState('')
  const listId=useId()
  const layout=useLinkedRSites(group.core)
  const sites=layout?.sites
  const siteLabels=layout?.siteLabels || {}
  const siteNames=Object.keys(sites||{})
  const chain=layout?.chain || []
  const components=layout?.components || []
  const graph=Boolean(layout?.graph)
  const batchPath=chain.length||graph ? splitPath : null
  const grouped=graph||chain.length>2
  const activeTab=batchPath ? tab : 'manual'
  const displayComponents=components.length>1
    ? components.map(component=>component.map(site=>siteLabels[site] || site).join('、'))
    : [(chain.length ? chain : siteNames).map(s=>siteLabels[s] || s).join(chain.length?'—':'、')]
  const rows=Object.entries(allowed ? draft.combinations || [] : draft.assignments)
  const currentIndex=Math.max(0,rows.findIndex(([id])=>id===selected))
  const current=rows[currentIndex]
  const initial=current ? (allowed ? group.combinations[currentIndex] : group.assignments[current[0]]) || [] : []
  const previousFragments=splitCombo(initial).ordinary
  const original=previousFragments.filter(part=>belongsToLinkedSites(part,sites||{}))
  const needsFullRules=hasClaimRestrictions||previousFragments.some(part=>{
    const owners=fragmentOwners(part)
    return owners.some(site=>siteNames.includes(site))&&owners.some(site=>!siteNames.includes(site))
  })
  const completed=rows.filter(([,parts])=>{
    const {values}=splitCombo(parts)
    return siteNames.length>0&&siteNames.every(site=>values[site]?.trim())
  }).length
  const rowName=allowed?'允许组合':'分子编号'
  const label=allowed?`第 ${currentIndex+1} 组`:`分子 ${current?.[0]||''}`
  const existingOptions=linkedROptions(draft)

  function applyAssignments(assignments, adoptedIds=[]) {
    const accepted=Object.entries(assignments).filter(([id, parts])=>
      JSON.stringify(draft.assignments[id])!==JSON.stringify(parts))
    if (accepted.length) setDraft(old=>({...old,assignments:{...old.assignments,...Object.fromEntries(accepted)}}))
    if (adoptedIds.length) {
      const selected=new Set(adoptedIds)
      setAdopted(old=>({...old,...Object.fromEntries(accepted.filter(([id])=>selected.has(id)))}))
    }
    return accepted.length
  }

  async function save(event) {
    event.preventDefault()
    if (saving||batchBusy||incomplete||draft===group||!siteNames.length) return
    setSaving(true);setError('')
    try { await onSave(draft,undefined,repairIds) }
    catch (err) { if (err.name!=='AbortError') setError(err.message) }
    finally { setSaving(false) }
  }

  async function saveWithOriginal({extended, original}) {
    if (repairIds.length) {
      setError('请先保存并复核已采用的建议，或取消本次修改，再选择保留两条通式。')
      return
    }
    setSaving(true);setError('')
    try { await onSave(extended, original) }
    catch (err) { if (err.name!=='AbortError') setError(err.message) }
    finally { setSaving(false) }
  }

  function openFullRules() {
    if (repairIds.length) setError('请先保存并复核已采用的建议，或取消本次修改，再打开完整规则。')
    else onFullRules(draft)
  }

  function requestClose() {
    if (saving) return
    if (batchMessage?.stop) batchMessage.stop()
    else if (batchBusy) return
    onClose()
  }
  return <Modal title="设置相连变量拆分" pending={saving?'正在保存拆分结果…':batchMessage} onClose={requestClose}>
    <form className="dialog-form linked-r-editor" inert={saving?'':undefined} onSubmit={save}>
      {layout?.error ? <p className="field-error" role="alert">{layout.error}</p> : !sites ? <Busy>正在读取连接端点…</Busy> : <>
        <div className="linked-r-layout">
        <div className="linked-r-overview">
          <strong>当前通式</strong>
          <Mol smiles={group.core} atoms={anchor==null?null:[anchor]} xSites={group.x_sites??Number(Boolean(group.x1))}
            alt="当前通式" monochrome/>
          <p className="linked-r-intro">相连变量　<strong>{displayComponents.join(' / ')}</strong></p>
        </div>
        <div className="linked-r-work">
        {activeTab==='manual'&&<LinkedRGuide sites={sites} siteLabels={siteLabels} listId={listId}
          options={existingOptions} onHighlight={setAnchor} compact/>}
        {batchPath&&<>
          <div className="chips" role="tablist" aria-label="相连变量拆分方式">
            <button type="button" role="tab" className={'chip '+(tab==='position'?'selected':'')} aria-selected={tab==='position'}
              disabled={saving||batchBusy} onClick={()=>setTab('position')}>{graph?'按端点拆分':'按位置拆分（推荐）'}</button>
            {!grouped&&<button type="button" role="tab" className={'chip '+(tab==='exact'?'selected':'')} aria-selected={tab==='exact'}
              disabled={saving||batchBusy} onClick={()=>setTab('exact')}>按相同片段拆分</button>}
            <button type="button" role="tab" className={'chip '+(tab==='manual'?'selected':'')} aria-selected={tab==='manual'}
              disabled={saving||batchBusy} onClick={()=>setTab('manual')}>单独调整拆分方式</button>
          </div>
          {tab!=='manual'&&(grouped ? <LinkedChainBatch path={batchPath} name={group.name} assignments={draft.assignments}
            staged={staged} setStaged={setStagedCuts} held={held} setHeld={setHeld}
            labels={siteLabels} saving={saving} onApply={applyAssignments} busy={batchBusy} onBusy={setBatchMessage} onRetain={saveWithOriginal} graph={graph}/> :
          <LinkedRBatch path={batchPath} name={group.name} assignments={draft.assignments}
            canReset={draft!==group} saving={saving} mode={tab}
            onApply={applyAssignments} onReplaceAll={merged=>setDraft(old=>({...old,assignments:merged}))}
            onReset={()=>{setDraft(group);setAdopted({})}} busy={batchBusy} onBusy={setBatchMessage}/>)}
        </>}
        {activeTab==='manual'&&<>
        {batchPath&&<p className="muted">优先使用{graph?'「按端点拆分」':'「按位置拆分」'}，个别特殊分子可在这里微调。</p>}
        {Array.isArray(draft.combinations)&&<Field label="填写范围"><select aria-label="填写范围" value={allowed?'allowed':'assigned'} onChange={event=>{
          setAllowed(event.target.value==='allowed');setSelected(null)
        }}><option value="assigned">逐分子取值</option><option value="allowed">自定义允许组合</option></select></Field>}
        {current&&<>
          <div className="linked-r-row-picker">
            <Field label={rowName}><select aria-label={rowName} value={current[0]} onChange={event=>setSelected(event.target.value)}>
              {rows.map(([id],index)=><option key={id} value={id}>{allowed?`第 ${index+1} 组`:id}</option>)}
            </select></Field>
            <small className="muted" role="status">已填写 {completed} / {rows.length}</small>
          </div>
          {original.length>0&&<div className="linked-r-original-box">
            <strong>拆分前的原片段</strong>
            <div className="linked-r-original">{original.map((part,index)=><div key={index}>
              <Mol smiles={part} alt="拆分前的片段" compact monochrome substituent/>
            </div>)}</div>
          </div>}
          <small className="muted">可点「画布绘制」直接画图、点击已有结构复用，或按上方端点编号填写 SMILES。</small>
          <LinkedRCombo key={`${allowed}:${current[0]}`} combo={current[1]} sites={sites} siteLabels={siteLabels} listId={listId} label={label} compact
            options={existingOptions} openEditor={openEditor}
            onChange={value=>setDraft(old=>allowed ? {...old,combinations:old.combinations.map((row,index)=>index===currentIndex?value:row)}
              : {...old,assignments:{...old.assignments,[current[0]]:value}})}/>
          <div className="linked-r-navigation">
            <button type="button" className="text-button" disabled={currentIndex===0} onClick={()=>setSelected(rows[currentIndex-1][0])}>上一条</button>
            <button type="button" className="text-button" disabled={currentIndex===rows.length-1} onClick={()=>setSelected(rows[currentIndex+1][0])}>下一条</button>
          </div>
        </>}
        {!current&&<p className="muted">在完整规则中添加{rowName}后即可填写取值。</p>}
        {(needsFullRules||!current)&&<button type="button" className="text-button" onClick={openFullRules}>在完整规则中核对其他取代基或条款</button>}
        </>}
        </div>
        </div>
      </>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">
        {incomplete&&tab==='manual'
          ? <small className="muted">请回到按端点拆分，完成或重置暂存的选择。</small>
          : draft!==group ? <small className="muted">有未保存的修改</small>
          : !batchBusy&&siteNames.length>0&&<small className="muted">选择拆分方式或修改取值后可保存</small>}
        <button type="button" className="button secondary" disabled={saving||(batchBusy&&!batchMessage.stop)} onClick={requestClose}>取消</button>
        <button className="button primary linked-save-current" disabled={!siteNames.length||draft===group||saving||batchBusy||incomplete}>{saving?'保存中…':'保存并重新核算'}</button>
      </div>
    </form>
  </Modal>
}

export { LinkedRCombo, LinkedRGuide, linkedROptions, linkedRValue, useLinkedRSites } from './LinkedRSites'
export { ChainClassPreview } from './LinkedCutPreview'

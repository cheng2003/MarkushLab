import { api } from '../../services/api'
import { migrationNotes } from '../revisions/RevisionSave'
import { atomSiteCount } from '../formulas/ruleModel'
import { fragmentEdits } from '../structure-editor/fragmentEdits'

export function draftFigures({root,batch,version,old,outcome,totalFormulaJob,showingAssisted,
  openEditor,saveChange,onSaved}) {
  const revisionId=version?.revision.id
  function openDraftFigure(item, fragment = false, fromTotal = false, location = undefined, initialMode = 'replace') {
    const sourceLabel = fromTotal ? '单一通式' : '基础草稿'
    const query = fromTotal ? '?'+new URLSearchParams({
      total_job:totalFormulaJob.id, ...(showingAssisted?{assisted:'true'}:{}),
    }) : ''
    const hint = fragment
      ? location
        ? '请保留原有连接端点、编号和键型。修改会更新当前通式中引用该取值的组合。'
        : `请保留 ${item.sites.map(site=>`R${site}`).join('、')} 的连接端点（波浪线）和键型。`
      : item.x_sites ? '请保留图中已有的 X 位编号。' : ''
    const cdxml = new URLSearchParams({smiles:item.smiles, x_sites:String(item.x_sites || 0), substituent:String(fragment)})
    const nestedValue = location?.split_id && item.label !== location.template_label
    const canSplitHere = fragment && ((!location?.linked_site && !location?.split_id) || nestedValue) && item.sites?.length === 1
    const fragmentTarget = location && {group:location.group, linked_site:location.linked_site, split_id:location.split_id}
    const connectionNote = location?.connections
      ? `波浪线端从左至右依次连接 ${location.connections.join('、')}。`
      : location?.split_id
        ? item.label === location.template_label
          ? `波浪线端接回 ${location.site_label}，请保留 ${location.variables.join('、')} 的位置标记。`
          : `波浪线端接回 ${location.site_label} 的子位点骨架。`
        : undefined
    const edits = fragment && fragmentEdits({root,revision:revisionId,original:item.smiles,
      group:location?.group,query,saveChange,onSaved})
    const splitConfig = canSplitHere ? edits.split(item.sites[0],nestedValue ? location.split_id : null) : null
    const revisionPath = root+'/revisions/'+revisionId
    const savedGroup = !fragment && !fromTotal && version?.revision.data.groups.find(group=>group.name===item.group)
    const canRetry = savedGroup && !item.linked_r && savedGroup.core===item.smiles &&
      (outcome?.unassigned_ids?.length>0 || Object.keys(savedGroup.assignments).some(id=>!outcome?.verified_ids?.includes(id)))
    let preview
    openEditor(item.smiles, async (value,checkCanvas)=>{
      if (value?.lockGroup) {
        checkCanvas?.()
        const result=await api(root+'/batches/'+batch.id+'/drawing/locks',{method:'POST',body:{
          expected_head:revisionId,group:value.lockGroup,pins:value.pins,
        }})
        await onSaved(result,'已固定所选骨架并另存版本。后续调整将保留选中的原子和连接。')
        return
      }
      const result=fragment
        ? await edits.replace(value,checkCanvas,fragmentTarget)
        : await api(revisionPath+'/core/apply'+query,{method:'POST',body:value})
      const notes = !fragment && preview?.preview_id===value.preview_id && migrationNotes(preview[value.choice])
      await onSaved(result, notes?.length ? '已保存新版本。'+notes.join('') : undefined)
    }, {
      lockGroup:savedGroup && savedGroup.core===item.smiles && !old && !version.revision.reviewed_at &&
        version.revision.stage===1 ? savedGroup.name : null,
      lockChoices:savedGroup?.atom_choices,
      retrySavedCore:canRetry ? ()=>api(revisionPath+'/core/preview',
        {method:'POST',body:{group:item.group,replacement:item.smiles,retry_saved:true}}) : null,
      previewCore:fragment ? null : async (replacement,position_strategy)=>{
        preview = await api(revisionPath+'/core/preview'+query,
          {method:'POST',body:{group:item.group,replacement,format:'molfile',position_strategy}})
        return preview
      },
      title:`编辑结构 · ${item.label}`,
      hint:hint+(fragment
        ? canSplitHere
          ? `仅修改当前这一个片段。若想把大基团拆成多个子 R 位并批量归类同组片段，请切换到上方「进一步拆分取代基」。保存时会从${sourceLabel}生成新版本。`
          : `保存时会从${sourceLabel}生成新版本。`
        : `可以新增、相连或删除 R 位（删除 R 位时会自动清理旧分配并重算）。若只是想把某个大取代基写成 R1a/R1b 子位点层级，无需改通式，直接点击正文里的片段图选「进一步拆分取代基」即可。保存时会从${sourceLabel}生成新版本。`),
      cdxmlUrl:'/api/structure/cdxml?'+cdxml,
      submitLabel:'保存并重新核算', direct:true, formulaXSites:fragment?null:item.x_sites || 0,
      fragmentSites:fragment?(item.end_order || item.sites):null,
      fragmentConnectionNote:connectionNote,
      splitConfig,
      initialMode,
    })
  }
  async function removeFragmentSplit(split) {
    const result=await saveChange(revisionId,root+'/revisions/'+revisionId+'/fragment-split/remove',
      {split_id:split.id,group:split.group})
    await onSaved(result,'已撤销该子 R 位拆分并生成新版本。')
  }
  function openGroupFigure(item, label, fromTotal) {
    openDraftFigure({label, group:item.name, smiles:item.core, x_sites:atomSiteCount(item)}, false, fromTotal)
  }
  return {openDraftFigure,openGroupFigure,removeFragmentSplit}
}

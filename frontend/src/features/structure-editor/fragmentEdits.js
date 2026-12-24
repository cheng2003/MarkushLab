import { api } from '../../services/api'
import { applyConfirmedChange } from '../revisions/RevisionSave'

// A template belongs to a group, optionally inside an existing split. Only
// replacements carry linked_site / split_id. Candidate URLs retain the job.
export function fragmentEdits({root,revision,original,group,query='',confirmImpact=false,saveChange,onSaved}) {
  const path=root+'/revisions/'+revision+'/fragment'
  const target={original,group}

  function replace(replacement,checkCanvas,location={}) {
    const params=new URLSearchParams(query)
    if (confirmImpact) params.set('confirm_impact','true')
    const url=params.toString()?path+'?'+params:path
    return saveChange(revision,url,{...target,...location,replacement,format:'molfile'},checkCanvas)
  }

  function split(site,parentId) {
    const body=parentId?{...target,parent_id:parentId}:target
    const splitBody=(template,display_mode)=>({...body,template,display_mode,suggest_names:true,format:'molfile'})
    const url=path+'-split'
    return {
      site,nested:Boolean(parentId),treePath:url+'/tree'+query,treeBody:body,
      applyTree:async previewId=>onSaved(await applyConfirmedChange(root,revision,previewId)),
      onPreviewSplit:(template,mode)=>api(url+'/preview'+query,{method:'POST',body:splitBody(template,mode)}),
      onApplySplit:async(template,mode,checkCanvas,confirmedNames)=>{
        const result=await saveChange(revision,url+query,{...splitBody(template,mode),confirmed_names:confirmedNames},checkCanvas)
        await onSaved(result)
      },
    }
  }
  return {replace,split}
}

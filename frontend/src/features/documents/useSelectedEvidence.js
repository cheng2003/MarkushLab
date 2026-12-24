import {useCallback,useEffect,useState} from 'react'
import {api} from '../../services/api'

// Keep only evidence IDs in the tab. Resolve access again after a reload.
export function useSelectedEvidence({root,state},actor){
  const batch=state?.batch?.id
  const key=batch&&JSON.stringify(['evidence-selection',actor,root,batch])
  const [selection,setSelection]=useState(null)
  const setRefs=useCallback(rows=>{
    setSelection({key,rows})
    if(key)try{
      if(rows.length)sessionStorage.setItem(key,JSON.stringify(rows.map(r=>r.id)))
      else sessionStorage.removeItem(key)
    }catch{}
  },[key])
  useEffect(()=>{
    if(!key)return
    let ids
    try{ids=JSON.parse(sessionStorage.getItem(key))}catch{return}
    if(!Array.isArray(ids)||!ids.length)return
    const controller=new AbortController()
    async function restore(){
      const rows=[]
      for(const id of ids){
        if(controller.signal.aborted)return
        if(typeof id!=='string'||!id.match(/^[a-zA-Z0-9_-]+$/))continue
        try{rows.push(await api(root+'/evidence/'+id,{signal:controller.signal}))}
        catch(e){if(e.status!==404&&e.status!==403)return}
      }
      if(!controller.signal.aborted)setSelection(old=>old?.key===key?old:{key,rows})
    }
    restore()
    return ()=>controller.abort()
  },[key,root])
  return [key&&selection?.key===key?selection.rows:[],setRefs]
}

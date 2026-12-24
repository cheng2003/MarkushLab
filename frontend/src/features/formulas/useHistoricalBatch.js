import { useEffect, useState } from 'react'
import { api } from '../../services/api'

// Historical views can outlive a request. Keep their read-only source separate
// from current navigation, even if the incoming batch has the same record IDs.
export function useHistoricalBatch(root, batch, version, old) {
  const [historicalBatch,setHistoricalBatch]=useState(null)
  const historicalId=old&&version.revision.batch_id!==batch?.id?version.revision.batch_id:null
  const historical=historicalBatch?.root===root && historicalBatch.id===historicalId?historicalBatch:null
  const source=historicalId?historical?.batch:batch
  useEffect(()=>{
    if (!historicalId) return
    let active=true
    api(root+'/batches/'+historicalId)
      .then(value=>{
        if (value.id!==historicalId) throw new Error('返回的批次与历史版本不匹配。')
        if (active) setHistoricalBatch({root,id:historicalId,batch:value})
      })
      .catch(error=>{if (active) setHistoricalBatch({root,id:historicalId,error:error.message})})
    return ()=>{active=false}
  },[root,historicalId])
  return { historicalId, historical, source }
}

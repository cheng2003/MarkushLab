import React,{useState} from 'react'
import {api} from '../api'

const scopes={one:'仅当前编号',family:'同类待确认编号',identical:'相同片段',proximal:'近端相同且切口唯一'}

export function Description({stats}) {
  if(!stats)return null
  return <small>{stats.heavy} 个重原子 · {stats.rings} 个环 · {stats.carbonyl} 个羰基{stats.stereo>0?' · 有手性标记':''}</small>
}

export default function ChemicalAdvice({enabled,path,target,options,basis,choose,busy,setBusy}) {
  const [result,setResult]=useState(null)
  if(!enabled)return <small>当前未启用模型，可直接比较程序核验的方案。</small>
  async function ask(){
    setBusy('Agent 正在比较已还原的候选…')
    setResult(null)
    try{
      const data=await api(path+'/advise',{method:'POST',body:target})
      if(data.warning||data.defer)setResult(data)
      else{
        const index=options.findIndex(o=>o.id===data.action)
        setResult(index<0||basis!==data.basis?{warning:'候选依据已更新，请重新打开比较。'}:{...data,index})
      }
    }catch(e){setResult({warning:e.message})}
    finally{setBusy('')}
  }
  return <div className="ws-advice">
    <button className="button secondary small" disabled={!!busy} onClick={ask}>请 Agent 比较归属</button>
    <small>点击后仅发送候选的结构特征、位置编号及统计量，不发送分子式、结构串、项目或样本编号。</small>
    {result&&<>{result.warning?<p className="v2-warn">{result.warning}</p>:<>
      <strong>{result.defer?'建议人工决定':options[result.index].label+' · '+scopes[result.scope]+'（'+result.count+' 条）'}</strong>
      <p>{result.reason}</p>
      {!result.defer&&<button className="text-button" disabled={!!busy}
        onClick={()=>choose(result.index,result.scope)}>选中建议并核对</button>}
    </>}</>}
  </div>
}

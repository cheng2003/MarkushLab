import React,{useState} from 'react'
import {api} from '../api'
import {Busy,Modal,Mol} from '../common'
import {applyConfirmedChange,SaveImpact,usePreviewTicket} from '../Stage1Save'

function Candidate({item,active,choose,index,recommended}){
  usePreviewTicket(item.preview_id)
  return <button className="ws-pill" aria-pressed={active} onClick={choose}>
    {recommended?'★ ':''}方案 {index+1} · 保留 {item.remaining} 组
  </button>
}

export default function MergeDialog({workspace,onClose}){
  const {root,state:{version},refresh}=workspace
  const revision=version.revision.id
  const [result,setResult]=useState(null)
  const [picked,setPicked]=useState(null)
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')
  const [agent,setAgent]=useState(false)
  const choice=result?.choices.find(c=>c.id===picked)
  const advice=result?.advice
  async function calculate(){
    setBusy('正在比较骨架与环系，核对原始编号和变量位置…');setError('')
    try{
      const data=await api(root+'/revisions/'+revision+'/workspace/merge',{method:'POST',body:{use_model:agent}})
      setResult(data)
      setPicked(data.advice?.action||data.choices[0]?.id)
    }catch(e){setError(e.message)}finally{setBusy('')}
  }
  async function save(){
    setBusy('正在另存新版本…');setError('')
    try{
      await applyConfirmedChange(root,revision,choice.preview_id)
      onClose()
      await refresh('check')
    }catch(e){setError(e.message)}finally{setBusy('')}
  }
  const groups=version.revision.data.groups
  return <Modal wide title="比较相似骨架" pending={!!busy} onClose={()=>{if(!busy)onClose()}}>
    <div className="ws-cut">
      {!result?<section>
        <h3>现有 {groups.length} 组通式和固定结构</h3>
        <p>程序先比较共同骨架、环系和连接位置。保留已有人工示教及锁定，逐个编号回拼后最多显示三个合并方案。</p>
        {workspace.modelEnabled&&<label><input type="checkbox" checked={agent} disabled={!!busy}
          onChange={e=>setAgent(e.target.checked)}/>请 Agent 比较通过核验的方案</label>}
        {agent&&<p>向 WorkBuddy 发送分组数量、保留的重原子数、环大小、变量数、额外组合数和影响条数。不会发送原图、结构串或编号。</p>}
      </section>:<section>
        <p>参与比较 {result.eligible} 组 · 原样保留 {result.skipped.length} 组</p>
        {result.skipped.length>0&&<details><summary>查看保留原因和编号</summary>
          {result.skipped.map(s=><p key={s.name}>{s.name} · {s.reason} · {s.ids.join('、')}</p>)}</details>}
        {result.limited&&<p className="v2-warn">搜索达到限制或未全部完成，仅显示已核对的结果。</p>}
        {result.rejected.map(t=><p key={t} className="v2-warn">{t}</p>)}
        {advice&&<div className="ws-advice">{advice.warning||
          (advice.defer?'Agent 建议人工选择。':'Agent 建议先核对星标方案。')+advice.reason}</div>}
        <div className="ws-buttons">{result.choices.map((item,index)=><Candidate key={item.preview_id}
          {...{item,index}} active={item===choice} recommended={advice?.action===item.id} choose={()=>setPicked(item.id)}/>)}</div>
        {choice?<><div className="ws-cut-grid">
          <section><h3>合并前 · {choice.before.length} 组</h3><div className="ws-segments">
            {groups.filter(g=>choice.before.includes(g.name)).map(g=><div className="ws-part" key={g.name}>
              <b>{g.name}</b><Mol smiles={g.core} xSites={g.x_sites||0}/><small>{Object.keys(g.assignments).join('、')}</small>
            </div>)}</div></section>
          <section><h3>合并后 · {choice.after.length} 组</h3>
            {choice.after.map(g=><div className="ws-part" key={g.name}>
              <b>{g.name}</b><Mol smiles={g.core} xSites={g.x_sites||0}/><small>{g.ids.join('、')}</small>
            </div>)}
          </section>
        </div><div className="ws-impact"><strong>将调整 {choice.ids.length} 条 · {choice.ids.join('、')}</strong>
          <SaveImpact item={choice.strict}/></div></>:<p>暂时没有通过位置与整稿核验的合并方案。保留原稿。</p>}
      </section>}
      {error&&<p className="field-error" role="alert">{error}</p>}
      <div className="modal-footer">{busy&&<Busy>{busy}</Busy>}
        <button className="button secondary" disabled={!!busy} onClick={onClose}>取消</button>
        {!result&&<button className="button primary" disabled={!!busy} onClick={calculate}>试算合并影响</button>}
        {choice&&<button className="button primary" disabled={!!busy} onClick={save}>确认合并并保存新版本</button>}
      </div>
    </div>
  </Modal>
}

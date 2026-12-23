import React, { useEffect, useMemo, useState } from 'react'
import { api } from './api'
import { Mol } from './common'
import './FragmentChoices.css'

const evidenceReasons={
  competing_regions:'区域划分不唯一', multiple_landings:'有多个连接位置',
  alignment_limit:'达到比对上限', template_mismatch:'与当前通式不符',
  missing_evidence:'缺少完整证据', partial_evidence:'证据不完整', protected:'原有分配受保护',
  out_of_scope:'不在允许组合内', source_mismatch:'来源与原结构不符',
}

const reasons={
  available:'可用', protected:'锁定或受保护', previous:'保留原有选择', adopted:'已采用',
  manual:'保留单独选择', held:'已暂不采用', excluded:'已排除', undo:'已撤回',
  mapping:'连接位置不唯一', review:'待核对', rebuild:'无法完整回拼', conflict:'与其他选择不兼容',
  different:'不适用此切口', waiting:'还需选择关联片段',
}

function intersection(previous, values) {
  return previous?previous.filter(value=>values.includes(value)):values
}

// Keep whole-row option IDs. Never synthesize a set of R values in the browser.
export function resolveFragments(book, picks) {
  const possible=new Map(), chosen=new Map(), options=new Map()
  for(const pick of picks){
    const fragment=book?.fragments.find(f=>f.id===pick.fragment)
    const cut=fragment?.cuts.find(c=>c.id===pick.cut)
    if(!cut||chosen.has(pick.fragment))return null
    chosen.set(pick.fragment,pick)
    for(const id of pick.ids){
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      if(!values?.length)return null
      const overlap=intersection(possible.get(id),values)
      if(!overlap.length)return null
      possible.set(id,overlap)
    }
  }
  for(const [id,values] of possible)if(values.length===1)options.set(id,values[0])
  return {possible,chosen,options}
}

function without(picks, removed) {
  return picks.map(p=>({...p,ids:p.ids.filter(id=>!removed.has(id))})).filter(p=>p.ids.length)
}

export function useFragments(path, jobId, expectedHead, instruction, resume) {
  const [picks,setPicks]=useState(()=>resume?.fragment_picks||[])
  const [redo,setRedo]=useState(()=>resume?.fragment_redo||[])
  const [open,setOpen]=useState(!!(picks.length||redo.length))
  const [book,setBook]=useState(null)
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  const requested=open||!!picks.length||!!redo.length
  useEffect(()=>{
    if(!requested||book)return
    const controller=new AbortController()
    setError('')
    api(path+'/fragment-choices',{method:'POST',signal:controller.signal,
      body:{job_id:jobId,expected_head:expectedHead,instruction:instruction||''}})
      .then(value=>{if(!controller.signal.aborted)setBook(value)})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,jobId,expectedHead,instruction,requested,book,retry])
  const current=useMemo(()=>resolveFragments(book,picks),[book,picks])
  const reserved=useMemo(()=>new Set(picks.flatMap(p=>p.ids)),[picks])
  const active=!!picks.length
  function detach(ids) {
    const removed=new Set(ids)
    if(active)setPicks(previous=>without(previous,removed))
    if(redo.length)setRedo(previous=>without(previous,removed))
  }
  return {open,setOpen,error,book,picks,redo,active,reserved,detach,
    options:current?.options||new Map(),possible:current?.possible||new Map(),
    chosen:current?.chosen||new Map(),invalid:!current, retry:()=>setRetry(retry+1),
    apply(pick){
      if(!resolveFragments(book,[...picks,pick]))return
      setPicks([...picks,pick])
      setRedo([])
    },
    undo(){
      setRedo([...redo,picks.at(-1)])
      setPicks(picks.slice(0,-1))
    },
    forgetRedo(ids){
      if(redo.length)setRedo(previous=>without(previous,new Set(ids)))
    },
    replay(held){
      const restored=redo.at(-1)
      const ids=restored.ids.filter(id=>!held(id))
      if(!ids.length)return
      const next=[...picks,{...restored,ids}]
      if(!resolveFragments(book,next))return
      setPicks(next)
      setRedo(redo.slice(0,-1))
    },
    reset(){setPicks([]);setRedo([])},
  }
}

function eligibility(item,cut,model,held) {
  const groups=new Map(),ids=[]
  for(const row of item.rows) {
    const id=row.id
    let why=row.state
    if(why==='available'){
      const values=Object.hasOwn(cut.options_by_id,id)&&cut.options_by_id[id]
      const compatible=values&&intersection(model.possible.get(id),values)
      why=held(id)||(!values?'different':!compatible.length?'conflict':
        model.options.has(id)?'adopted':compatible.length>1?'waiting':'available')
    }
    if(!groups.has(why))groups.set(why,[])
    groups.get(why).push(id)
    if(why==='available'||why==='waiting')ids.push(id)
  }
  return {groups,ids}
}

function Option({item,cut,model,held,busy,apply}) {
  const {groups,ids}=eligibility(item,cut,model,held)
  const chosen=model.chosen.get(item.id)
  const waiting=groups.get('waiting')?.length||0
  const count=ids.length-waiting
  const label=cut.segments.map((s,i)=>item.labels[i]+' '+(s.atoms.length?s.atoms.length+' 个原子':
    s.kind==='hydrogen'?'氢':'直接键')).join(' · ')
  return <div className="fc-option">
    <strong>{label}</strong>
    <div className="fc-parts">{cut.segments.map((s,i)=><div key={s.site}>
      {s.atoms.length?<Mol compact monochrome substituent smiles={s.value} alt={item.labels[i]+' 的候选片段'}/>:
        <strong>{s.kind==='hydrogen'?'氢':s.value.includes('=')?'双键直连':s.value.includes('#')?'三键直连':'单键直连'}</strong>}
      <span>{item.labels[i]}</span>
    </div>)}</div>
    {cut.preference===true&&<small>符合已填写的偏好</small>}
    {cut.preference===false&&<small>与填写的偏好不同，请核对</small>}
    {cut.prior>0&&<small>已有 {cut.prior} 条相同选择</small>}
    {cut.opens_ring&&<small>涉及环内切口，请确认连接方向</small>}
    <details>
      <summary>{chosen?'本次选择 '+chosen.ids.length+' 条 · 跳过 '+(item.rows.length-chosen.ids.length)+' 条':
        <>可用 {count} 条{waiting>0&&' · 需联选 '+waiting+' 条'} · 跳过 {item.rows.length-ids.length} 条</>}</summary>
      {[...groups].map(([key,values])=><p key={key}><b>{reasons[key]} {values.length} 条</b>　{values.join('、')}</p>)}
    </details>
    {chosen?<small>可按编号单独调整，或撤销上次片段选择。</small>:
    <button type="button" className="button secondary small" disabled={busy||!ids.length}
      onClick={e=>{if(e.detail<2)apply({fragment:item.id,cut:cut.id,ids})}}>
      {waiting?'选择此切口':'应用此切口'}（{ids.length} 条）
    </button>}
  </div>
}

export default function FragmentChoices({model,held,busy,changed,onReview,canReview}) {
  const {book,picks,redo}=model
  const [focus,setFocus]=useState('')
  const [all,setAll]=useState(false)
  const items=book?.fragments||[]
  const next=items.find(f=>!model.chosen.has(f.id)&&f.cuts.some(c=>eligibility(f,c,model,held).ids.length))
  const item=items.find(f=>f.id===focus)||next||items[0]
  const chosen=item&&model.chosen.get(item.id)
  const deferred=item?.rows.filter(r=>r.deferred)||[]
  function update(fn){fn();setFocus('');setAll(false);changed()}
  return <section className="fc-panel" aria-label="按完整片段选择">
    <div className="fc-heading">
      <button type="button" className="text-button" aria-label="按完整片段选择" aria-expanded={model.open}
        onClick={()=>model.setOpen(!model.open)}>按完整片段选择</button>
      {!!picks.length&&<span role="status">已选 {picks.length} 种 · 已填入 {model.options.size} 条
        {model.reserved.size>model.options.size&&' · 需联选 '+(model.reserved.size-model.options.size)+' 条'}</span>}
      {!!picks.length&&<button type="button" className="text-button" disabled={busy}
        onClick={()=>update(model.undo)}>撤销上次片段选择</button>}
      {!!redo.length&&<button type="button" className="text-button" disabled={busy||!book||!redo.at(-1).ids.some(id=>!held(id))}
        onClick={()=>update(()=>model.replay(held))}>重做片段选择</button>}
    </div>
    {model.open&&<>
      {model.error?<p role="alert">{model.error} <button type="button" onClick={model.retry}>重新核验</button></p>
        :!book?<p role="status">正在逐条核对片段与连接位置…</p>
        :model.invalid?<p role="alert">原片段与当前候选不符。请重新预览或
          <button type="button" onClick={()=>update(model.reset)}>清除失效的片段选择</button></p>
        :<>
        {!item?<p>当前没有可按完整片段批选的切口。已验证的唯一结果保持不变。</p>
        :<>
          <label>选择片段（{items.length} 种）
            <select aria-label="选择完整片段" value={item.id} onChange={e=>{setFocus(e.target.value);setAll(false)}}>
              {items.map((f,i)=><option key={f.id} value={f.id}>
                {i+1} · {f.labels.join('—')} · {f.rows.length} 条 · 示例 {f.rows[0].id}{model.chosen.has(f.id)?' · 已选':''}
              </option>)}
            </select>
          </label>
          <div className="fc-body">
            <div className="fc-source">
              <Mol monochrome substituent smiles={item.structure} alt={item.labels.join('—')+' 完整片段'}/>
              <b>{item.labels.join('—')} · {item.rows.length} 条来源</b>
              <details><summary>按编号核对或单独调整</summary>
                {item.rows.map(r=><button type="button" key={r.id} className="text-button"
                  disabled={busy||!canReview(r.id)||!['available','previous'].includes(r.state)} onClick={()=>onReview(r.id)}>
                  {r.id} {reasons[r.state==='available'?(held(r.id)||(model.options.has(r.id)?'adopted':model.reserved.has(r.id)?'waiting':'available')):r.state]}
                </button>)}
              </details>
            </div>
            <div className="fc-options">
              {chosen?<Option key={chosen.cut} cut={item.cuts.find(c=>c.id===chosen.cut)} {...{item,model,held,busy}}/>
                :!item.cuts.length?<p>暂未证明可用的切口，请逐条核对。</p>
                :(all?item.cuts:item.cuts.slice(0,3)).map(c=>
                  <Option key={c.id} cut={c} {...{item,model,held,busy}} apply={pick=>update(()=>model.apply(pick))}/>)}
              {!chosen&&item.cuts.length>3&&<button type="button" className="text-button" onClick={()=>setAll(!all)}>
                {all?'收起其他切口':'展开全部 '+item.cuts.length+' 个切口'}
              </button>}
            </div>
          </div>
          {!!deferred.length&&<details><summary>{deferred.length} 条另有对称切法，无法唯一定位的切口未列入批选</summary>
            {deferred.map(r=>r.id).join('、')}。如需采用这些切法，请按编号单独核对。
          </details>}
        </>}
        {!!book.unresolved.length&&<details><summary>位置或证据待核对（{book.unresolved.length} 处）</summary>
          {book.unresolved.map((r,i)=><span key={i}>{r.id} · {r.sites.join('—')} · {evidenceReasons[r.reason]||'证据待核对'}　</span>)}
        </details>}
      </>}
    </>}
  </section>
}

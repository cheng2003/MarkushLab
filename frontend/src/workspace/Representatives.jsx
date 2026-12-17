import React, {useEffect, useRef, useState} from 'react'
import {ArrowLeft, ArrowRight, Check, GitCompareArrows, LockKeyhole, ScanLine, Sparkles, X} from 'lucide-react'
import {api} from '../api'
import {Busy, Mol} from '../common'
import './compare.css'

const kinds={common:'共同骨架',element:'原子变化',chain:'连接段差异',branch:'外围取代',unknown:'对应未定'}
const codes={R:'取代基',X:'原子', 'R+X':'取代基与原子',ring:'环系',length:'链长',link:'连接基',refine:'继续概括'}
const toggle=(array,k)=>array.includes(k)?array.filter(i=>i!==k):[...array,k]
const asList=ids=>ids.length?ids.join('、'):'无'

export function useRepresentatives(workspace) {
  const {root,actor,state:{batch,version},cursor}=workspace
  const base=root+'/batches/'+batch.id+'/representatives'
  const storage=JSON.stringify(['alignment',actor,base])
  const [prefs,setPrefs]=useState(()=>{
    try {return JSON.parse(sessionStorage.getItem(storage))||{}} catch {return {}}
  })
  const [rec,setRec]=useState(null)
  const [view,setView]=useState(null)
  const [result,setResult]=useState(null)
  const [waiting,setWaiting]=useState('')
  const [error,setError]=useState('')
  const count=prefs.count||6
  const lines=prefs.lines||rec?.points.map(p=>p.line)||[]
  const alternatives=prefs.alternatives||{}
  const head=version?.revision.id||null
  const payload={lines,alternatives,expected_head:head}
  const sign=JSON.stringify(payload)
  const active=cursor.mode==='representative'&&cursor.step==='design'
  const shown=active&&prefs.open&&!!lines.length
  const update=values=>{setPrefs(p=>({...p,...values}));setResult(null);setError('')}
  const select=(next,extra={})=>{
    const keep=next?.[0]===lines[0]
    if(!keep&&prefs.lock?.length){
      setError('请先返回对齐图解除本次锁定，再更换基准分子。')
      return
    }
    update({lines:next,alternatives:{},open:false,...(keep?{}:{selected:[],lock:[],flexible:[],bridge:[]}),...extra})
  }
  useEffect(()=>{
    try {sessionStorage.setItem(storage,JSON.stringify(prefs))} catch { /* memory only */ }
  },[storage,prefs])
  useEffect(()=>{
    if(!active)return
    const ctl=new AbortController()
    api(base+'?count='+count,{signal:ctl.signal}).then(data=>{
      if(!ctl.signal.aborted)setRec(data)
    }).catch(e=>{if(!ctl.signal.aborted)setError(e.message)})
    return ()=>ctl.abort()
  },[active,base,count])
  useEffect(()=>{
    if(!shown)return
    const ctl=new AbortController()
    setError('');setView(null);setWaiting('正在计算共同结构与对应位置…')
    api(base+'/align',{method:'POST',body:payload,signal:ctl.signal}).then(data=>{
      if(!ctl.signal.aborted)setView({...data,sign})
    }).catch(e=>{if(!ctl.signal.aborted)setError(e.message)})
      .finally(()=>{if(!ctl.signal.aborted)setWaiting('')})
    return ()=>{ctl.abort();setWaiting('')}
  },[shown,base,sign])
  const {selected=[],lock=[],flexible=[]}=prefs
  const tryRequest=useRef(null)
  useEffect(()=>()=>{tryRequest.current?.abort()},[shown,sign])
  async function run(operation,useModel=false,values={}) {
    if(!view||waiting||view.sign!==sign)return
    const ctl=new AbortController()
    tryRequest.current=ctl
    setWaiting(useModel?'本机整批试算后请 AI 评议候选…':'正在核对整批取值与结构还原…')
    setError('')
    try {
      const data=await api(base+'/try',{method:'POST',signal:ctl.signal,body:{
        ...payload,basis:view.basis,selected,lock,flexible,bridge:prefs.bridge||[],operation,use_model:useModel,...values,
      }})
      if(!ctl.signal.aborted)setResult({...data,sign})
    } catch(e) {if(!ctl.signal.aborted)setError(e.message)}
    finally {if(!ctl.signal.aborted)setWaiting('')}
  }
  return {rec,lines,prefs,count,view:view?.sign===sign?view:null,shown,update,select,selected,lock,flexible,
    result:result?.sign===sign?result:null,waiting,error,run}
}

export function RepresentativeTools({row,batch,navigate,drawing,locked,comparison}) {
  const {rec,lines,count,update,select,error}=comparison
  const selected=lines.includes(row.line)
  const valid=!row.problems.length&&row.key
  const entries=lines.map(line=>batch.records.find(r=>r.line===line)).filter(Boolean)
  return <>
    <h2>从代表分子开始</h2>
    <button className="button primary" disabled={locked||!valid} onClick={()=>drawing.current.openCanvas(row)}>
      <ScanLine size={16}/>从该分子选母核</button>
    <div className="v2-row"><h3>代表分子</h3>
      <select aria-label="推荐数量" value={count} onChange={e=>select(undefined,{count:Number(e.target.value)})}>
        {Array.from({length:10},(_,i)=><option key={i} value={i+1}>推荐 {i+1} 条</option>)}
      </select></div>
    {error&&<p role="alert">{error}</p>}
    {!rec&&!error&&<Busy>正在选择代表分子…</Busy>}
    <div className="rv-chips">
      {entries.map((item,i)=><div className="rv-chip" key={item.line}>
        <button className="v2-plain" onClick={()=>navigate({line:item.line})}>
          <strong>{item.id}</strong><small>{i===0?'基准 · ':''}{rec?.points.find(p=>p.line===item.line)?.reason||'手动选入'}</small>
        </button>
        <button className="v2-plain" aria-label={'移出 '+item.id} onClick={()=>select(toggle(lines,item.line))}><X size={14}/></button>
      </div>)}
    </div>
    <div className="rv-actions">
      <button className="text-button" disabled={!valid||(!selected&&lines.length>=10)}
        onClick={()=>select(toggle(lines,row.line))}>{selected?'移出':'加入'} {row.id}</button>
      <button className="text-button" disabled={!valid} onClick={()=>select([row.line])}>仅选当前</button>
      <button className="text-button" onClick={()=>select(undefined)}>恢复推荐</button>
    </div>
    <button className="button secondary" disabled={!lines.length} onClick={()=>update({lines,open:true})}>
      <GitCompareArrows size={16}/>对齐比较与变量建议 · {lines.length}</button>
    <small>首个分子作基准。推荐兼顾指纹相似度、环系与多样性，试算使用全部 {batch.records.length} 条输入。</small>
  </>
}

function Graph({item,reference,active,comparison}) {
  const {update,selected,lock,flexible,waiting}=comparison
  const hit=(idx)=>{if(!waiting&&idx!=null)update({selected:toggle(selected,idx)})}
  const corresponding=item.atoms.find(a=>(reference?a.i:a.ref)===active)
  const live=corresponding?corresponding.symbol+(corresponding.h?'H'+(corresponding.h===1?'':corresponding.h):''):'无对应'
  return <div className="rv-graph">
    <svg viewBox="0 0 600 340" aria-label={'对齐结构 '+item.id}>
      <image width="600" height="340" href={'data:image/png;base64,'+item.image}/>
      {reference&&item.bonds.map(b=>{
        const a=item.atoms[b.a],z=item.atoms[b.b]
        if(b.ring||!b.single)return null
        return <line key={b.i} className="rv-edge" x1={a.x} y1={a.y} x2={z.x} y2={z.y} strokeWidth="14"
          onClick={()=>!waiting&&update({selected:[b.a,b.b]})}><title>选择切分键 {b.a+1}—{b.b+1}</title></line>
      })}
      {item.atoms.map(a=>{
        const k=reference?a.i:a.ref
        const chosen=selected.includes(k)
        return <g key={a.i} transform={'translate('+a.x+' '+a.y+')'} className={k!=null?'rv-target':''}
          role={k!=null?'button':undefined} aria-label={'分子 '+item.id+' 原子 '+(a.i+1)+' '+a.symbol}
          aria-pressed={chosen} tabIndex={k!=null?0:undefined} onClick={()=>hit(k)}
          onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();hit(k)}}}>
          <title>原子 {a.i+1} · {a.symbol} · {k!=null?kinds[a.kind]:'无共同位置'}</title>
          {lock.includes(k)&&<circle r="17" fill="none" stroke={flexible.includes(k)?'#1773cf':'#193a4e'} strokeDasharray="5 3" strokeWidth="3"/>}
          <circle r="13" stroke={chosen?'#045b49':'none'} strokeWidth="3" fill={chosen?'#169b7420':'transparent'}/>
          {chosen&&<text y="-21" fontSize="16" textAnchor="middle" fill="#064b40" stroke="white" strokeWidth="4" paintOrder="stroke">{k+1}</text>}
        </g>
      })}
    </svg>
    {active!=null&&<small>基准原子 {active+1} · {live}{corresponding?' · '+kinds[corresponding.kind]:''}</small>}
  </div>
}

function Proposals({result,drawing,locked,total,comparison}) {
  const [dismissed,setDismissed]=useState([])
  const [picked,setPicked]=useState(null)
  const options=result.proposals.filter(o=>!dismissed.includes(o.id))
  const agent=result.agent
  const current=options.find(o=>o.id===picked)||options.find(o=>o.id===agent?.action)||options[0]
  const parent=result.proposals.find(o=>o.id===current?.parent)
  return <section className="rv-review" aria-label="整批变量试算">
    <div className="v2-row"><h3>整批试算 · {total} 条输入</h3>
      <button className="text-button" onClick={()=>comparison.update({})}>取消试算</button></div>
    {agent&&<p className="rv-ai">{agent.warning||<>AI 建议先核对带星标的方案。{agent.reason}</>}</p>}
    {agent?.previous&&<p>已验证后续动作 {agent.next}，保留上一步还原的分子，新增 {asList(agent.gained)}。
      <button className="text-button" onClick={()=>{setDismissed([]);setPicked(agent.previous)}}>对照前一步</button></p>}
    {agent?.followup_warning&&<p className="v2-warn">{agent.followup_warning}</p>}
    {agent?.trace?.length>1&&<details open><summary>逐轮核对</summary>{agent.trace.map(t=>
      <p key={t.turn}>第 {t.turn} 轮 · {t.move} · 新增 {asList(t.gained)} · 待处理 {t.remaining} 条
        <button className="text-button" onClick={()=>{setDismissed([]);setPicked(t.action)}}>查看此轮</button></p>)}</details>}
    {agent?.stopped&&<p className="v2-warn">后续动作 {agent.next} 未采用。{agent.stopped}</p>}
    {!!result.invalid.length&&<p className="v2-warn">输入异常行 {asList(result.invalid)}，未计入匹配。</p>}
    {result.limited&&<p className="v2-warn">候选搜索已达上限，仅展示已算完的方案。</p>}
    {!!result.rejected.length&&<details open={!options.length}>
      <summary>未采用的动作与约束冲突 · {result.rejected.length}</summary>
      {result.rejected.map((issue,i)=><p key={i}>{issue.reason}。{issue.conflict}</p>)}
    </details>}
    {!options.length&&<p>没有可用建议。可保留选区并指定切口，或返回画布调整。</p>}
    {dismissed.length>0&&<button className="text-button" onClick={()=>setDismissed([])}>显示已略过的 {dismissed.length} 项</button>}
    {current&&<>
      <div className="rv-choice">
        {options.map((o,i)=><button key={o.id} aria-pressed={o===current} onClick={()=>setPicked(o.id)}>
          {agent?.action===o.id?'★ ':''}{i+1} · {codes[o.operation]} <b>{o.matched.length}/{total}</b>
        </button>)}
      </div>
      <div className="rv-pair">
        <div><small>{parent?'上一步':'基准分子'}</small>
          {parent?<Mol smiles={parent.group.core} xSites={parent.group.x_sites} alt="上一步通式"/>:
            <img src={'data:image/png;base64,'+comparison.view.views[0].image} alt="试算前基准图"/>}</div>
        <ArrowRight size={16}/>
        <div><small>{current.labels.join(' · ')}</small><Mol smiles={current.group.core} xSites={current.group.x_sites} alt="试算后通式"/></div>
      </div>
      <p>{current.reason}。保留 {current.fixed} 个重原子。</p>
      {!!current.boundary?.length&&<p>基准图切口 {current.boundary.map(pair=>pair.join('—')).join('、')}</p>}
      {!!current.x_atoms?.length&&<p>基准图可变原子 {asList(current.x_atoms)}</p>}
      {!!current.lost_baseline?.length&&<p className="v2-warn">基准图原有编号未能唯一还原 {asList(current.lost_baseline)}</p>}
      {current.group.atom_choices&&<p>{Object.entries(current.group.atom_choices).map(([k,v])=>k+' 选自 '+v.join(' 或 ')).join('，')}</p>}
      <div className="rv-stats"><span>唯一还原 <b>{current.matched.length}</b></span><span>待确认 <b>{current.ambiguous.length}</b></span>
        <span>未解决 <b>{current.unresolved.length}</b></span></div>
      <details><summary>相对{parent?'上一步':'基准原图'}新增 {current.gained.length}，失去 {current.lost.length} · 查看编号</summary>
        <p>新增 {asList(current.gained)}</p><p>失去 {asList(current.lost)}</p>
        <p>待确认 {asList(current.ambiguous)}</p>
        {current.unresolved.map(r=><p key={r.id}>{r.id} · {r.reason}</p>)}
      </details>
      <p>试算不改稿。{current.pins.length?'保存时将锁定本次采用的分子。':''}已有人工决定与整稿影响将在下一步复核。</p>
      <div className="rv-actions">
        <button className="button primary" disabled={locked||!(current.matched.length+current.ambiguous.length)}
          onClick={()=>drawing.current.openFormula({...current.group,name:'代表分子试算'},true,current.pins)}>带入整批匹配</button>
        <button className="text-button" onClick={()=>setDismissed([...dismissed,current.id])}>略过此项</button>
      </div>
    </>}
  </section>
}

export function Comparison({comparison,batch,drawing,locked}) {
  const {rec,lines,view,waiting,selected,lock,flexible,prefs,select,update,error,run,result}=comparison
  const [rounds,setRounds]=useState(1)
  const reference=view?.views[0]
  const active=selected.at(-1)
  const right=useRef()
  useEffect(()=>{if(result||waiting||error)right.current?.scrollTo({top:0})},[result,waiting,error])
  return <div className="rv-layout">
    <section className="v2-panel rv-board">
      <div className="v2-row">
        <button className="v2-plain" onClick={()=>update({open:false})}><ArrowLeft size={15}/> 调整代表分子</button>
        <div className="rv-legend">{Object.entries(kinds).map(([k,v])=><span key={k} className={k}>{v}</span>)}</div>
      </div>
      {!!prefs.transferLines?.length&&<details><summary>自动方案待处理 {prefs.transferLines.length} 条 · 当前对齐 {lines.length} 条，整批都会核验</summary>
        {prefs.transferLines.map(line=><button className="rv-pill" key={line} aria-pressed={lines.includes(line)}
          disabled={!!waiting||lines.includes(line)} onClick={()=>select([lines[0],line,...lines.slice(1)].slice(0,10),{open:true})}>
          {batch.records.find(r=>r.line===line)?.id}</button>)}
      </details>}
      {view?.message&&<p className="v2-warn">{view.message}</p>}
      <div className="rv-tiles">
        {view?.views.map((item,i)=><article key={item.line}>
          <div className="v2-row">
            <b>{i===0?'基准 · ':''}{item.id}</b>
            {item.options>1&&<select aria-label={'调整 '+item.id+' 的对应位置'} value={item.option} disabled={!!waiting}
              onChange={e=>update({alternatives:{...prefs.alternatives,[item.line]:Number(e.target.value)}})}>
              {Array.from({length:item.options},(_,n)=><option value={n} key={n}>对应 {n+1} / {item.options}</option>)}
            </select>}
            {i>0&&<button className="text-button" disabled={!!waiting||!!lock.length}
              onClick={()=>select([item.line,...lines.filter(l=>l!==item.line)],{open:true})}>设为基准</button>}
          </div>
          <Graph reference={i===0} {...{item,active,comparison}}/>
        </article>)}
      </div>
    </section>
    <aside className="v2-panel rv-inspector" ref={right}>
      {waiting&&<Busy>{waiting}</Busy>}
      {error&&<p role="alert">{error}</p>}
      {result&&!waiting&&<Proposals key={JSON.stringify(result.proposals.map(o=>o.id))} {...{result,drawing,locked,comparison}} total={batch.records.length}/>}
      {reference&&<fieldset disabled={!!waiting}>
        <h3>在基准图上指定位置</h3>
        <p>点原子多选，点非环单键选择切口。其他图同步圈出对应位置，虚线表示锁定。保留拓扑时仅允许指定 X 位变化。</p>
        <div className="rv-actions">
          {reference.rings.map((ring,i)=><button key={i} className="rv-pill" aria-pressed={ring.every(a=>selected.includes(a))}
            onClick={()=>update({selected:ring})}>选中环 {i+1}</button>)}
          <button className="rv-pill" disabled={!view.common.length} onClick={()=>update({selected:view.common})}>共同结构</button>
          <button className="text-button" onClick={()=>update({selected:[]})}>清空选区</button>
        </div>
        <small>已选 {selected.length} 个原子 · {asList(selected.map(i=>i+1))}</small>
        {lock.length?<div className="rv-pinned">
          <b><LockKeyhole size={14}/> {flexible.length||prefs.bridge?.length?'保留拓扑':'完全锁定'} · {lock.length} 个原子</b>
          <p>允许 X 变化的原子 · {asList(flexible.map(i=>i+1))}</p>
          <button className="text-button" disabled={!selected.length||selected.some(i=>!lock.includes(i)||prefs.bridge?.includes(i))}
            onClick={()=>update({flexible:[...new Set([...flexible,...selected])]})}>允许选中位置设 X</button>
          <button className="text-button" disabled={!selected.length||selected.some(i=>!lock.includes(i)||flexible.includes(i))}
            onClick={()=>update({bridge:selected})}>允许选中环内链设 L 或可变链长</button>
          {!!prefs.bridge?.length&&<p>保留两端的环内链 · {asList(prefs.bridge.map(i=>i+1))}</p>}
          {(flexible.length>0||!!prefs.bridge?.length)&&<button className="text-button" onClick={()=>update({flexible:[],bridge:[]})}>恢复完全锁定</button>}
          <button className="text-button" onClick={()=>update({lock:[],flexible:[],bridge:[]})}>解除本次锁定</button>
        </div>:<button className="button secondary" disabled={!selected.length}
          onClick={()=>update({lock:selected,selected:[],flexible:[]})}><LockKeyhole size={15}/>完全锁定选区</button>}
        <div className="rv-actions">
          {[['keep','保留母核'],['cut','在此键切分'],['atom','设为 X'],['link','设为 L'],['length','可变链长'],['ring','环变量']].map(([op,label])=>
            <button className="rv-pill" key={op} disabled={!selected.length||(op==='cut'&&selected.length!==2)} onClick={()=>run(op)}>{label}</button>)}
        </div>
        <div className="rv-next">
          {rec?.agent&&<label>外部评议上限 <select value={rounds} onChange={e=>setRounds(Number(e.target.value))}>
            {[1,2,3].map(n=><option key={n} value={n}>{n} 轮</option>)}</select> 每轮最多重试一次，未增加覆盖即停止</label>}
          {rec?.agent&&<button className="button primary" onClick={()=>run('suggest',true,{rounds})}>
            <Sparkles size={16}/>请 AI 比较候选</button>}
          <button className={'button '+(rec?.agent?'secondary':'primary')} onClick={()=>run('suggest')}><Check size={16}/>试算整批变量建议</button>
          {rec?.agent&&<small>AI 评议会将候选动作、原子和键的序号与汇总数量发送给 WorkBuddy，不发送结构或原编号。</small>}
        </div>
      </fieldset>}
    </aside>
  </div>
}

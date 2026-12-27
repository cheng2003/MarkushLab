import React, {useEffect, useRef, useState} from 'react'
import {ArrowLeft, ArrowRight, Check, GitCompareArrows, LockKeyhole, ScanLine, Sparkles, X} from 'lucide-react'
import {api} from '../../../services/api'
import {previewRequest} from '../../../services/aiPreview'
import BatchReview from '../../../components/BatchReview'
import {Busy, Mol} from '../../../components/WorkbenchUi'
import {BoundaryGuide, SelectionHints, useBoxSelection} from './CoreBoundary'
import {IterationReview, TrialStats, TrialDetails, HistoryLocks} from './SeriesReview'
import './compare.css'

const kinds={common:'共同骨架',element:'原子变化',chain:'连接段差异',branch:'外围取代',unknown:'对应未定'}
const codes={R:'取代基',X:'原子', 'R+X':'取代基与原子',ring:'环系',length:'链长',link:'连接基',refine:'继续概括'}
const toggle=(array,k)=>array.includes(k)?array.filter(i=>i!==k):[...array,k]
const asList=ids=>ids.length?ids.join('、'):'无'

export function useRepresentatives(workspace,enabled) {
  const {root,actor,state:{batch,version},cursor}=workspace
  const base=root+'/batches/'+batch.id+'/representatives'
  const storage=JSON.stringify(['alignment',actor,base])
  const [prefs,setPrefs]=useState(()=>{
    try {return JSON.parse(sessionStorage.getItem(storage))||{}} catch {return {}}
  })
  const [rec,setRec]=useState(null)
  const [view,setView]=useState(null)
  const [result,setResult]=useState(null)
  const originalTrial=useRef(null)
  const [waiting,setWaiting]=useState('')
  const [error,setError]=useState('')
  const count=prefs.count||6
  const lines=prefs.lines||rec?.points.map(p=>p.line)||[]
  const alternatives=prefs.alternatives||{}
  const head=version?.revision.id||null
  const payload={lines,alternatives,expected_head:head}
  const sign=JSON.stringify(payload)
  const active=enabled&&cursor.step==='design'
  const shown=active&&prefs.open&&!!lines.length
  const handoff=prefs.handoff
  function transfer({lines:next,source,transferLines,useExisting}){
    if(!next.length||prefs.lock?.length&&!useExisting)return
    stop()
    originalTrial.current=result
    const before=prefs.handoff?.before||prefs
    const context={before,source,line:cursor.line,head,job:workspace.state.design.id}
    setPrefs({...(useExisting?before:{count}),lines:next,open:true,handoff:context,transferLines})
    setError('');setResult(null)
    workspace.navigate({mode:'representative',line:next[0]},{temporary:true})
  }
  function leaveTransfer(mode='auto'){
    if(!handoff)return
    stop()
    setPrefs(handoff.before)
    setResult(head===handoff.head?originalTrial.current:null)
    originalTrial.current=null
    setError('')
    workspace.navigate(mode==='auto'?{mode,line:handoff.line}:{mode})
  }
  useEffect(()=>{
    if(handoff&&(head!==handoff.head||cursor.mode!=='representative'||workspace.state.design?.id!==handoff.job)){
      setPrefs(handoff.before)
      setResult(null)
      originalTrial.current=null
    }
  },[handoff,head,cursor.mode,workspace.state.design?.id])
  const tryRequest=useRef(null)
  function stop(){
    tryRequest.current?.abort()
    tryRequest.current=null
    setWaiting('')
  }
  const update=values=>{
    if(tryRequest.current)stop()
    setPrefs(p=>({...p,...('selected' in values?{beforeRepair:null}:{}),...values}))
    setResult(null);setError('')
  }
  const select=(next,extra={})=>{
    const keep=next?.[0]===lines[0]
    if(!keep&&prefs.lock?.length){
      setError('请先返回对齐图解除本次锁定，再更换基准分子。')
      return
    }
    // Mapping numbers belong to an exact ordered set of inputs, not just a row.
    const saved={...prefs.mappings,[lines.join(',')]:alternatives}
    const mappings=Object.fromEntries(Object.entries(saved).slice(-10))
    update({lines:next,alternatives:next?mappings[next.join(',')]||{}:{},mappings,beforeRepair:null,priorLines:null,
      open:false,...(keep?{}:{selected:[],lock:[],flexible:[],bridge:[]}),...extra})
  }
  useEffect(()=>{
    try {sessionStorage.setItem(storage,JSON.stringify(prefs))} catch { /* memory only */ }
  },[storage,prefs])
  useEffect(()=>{
    if(!active||rec?.requested===count)return
    const ctl=new AbortController()
    setRec(null)
    api(base+'?count='+count,{signal:ctl.signal}).then(data=>{
      if(!ctl.signal.aborted)setRec({...data,requested:count})
    }).catch(e=>{if(!ctl.signal.aborted)setError(e.message)})
    return ()=>ctl.abort()
  },[active,base,count])
  useEffect(()=>{
    // A tab switch keeps the alignment and any trial on this exact basis.
    if(!shown||view?.sign===sign)return
    const ctl=new AbortController()
    setError('');setView(null);setWaiting('正在计算共同结构与对应位置…')
    api(base+'/align',{method:'POST',body:payload,signal:ctl.signal}).then(data=>{
      if(!ctl.signal.aborted){
        setView({...data,sign})
        setResult(prior=>prior?.basis===data.basis?prior:null)
      }
    }).catch(e=>{if(!ctl.signal.aborted)setError(e.message)})
      .finally(()=>{if(!ctl.signal.aborted)setWaiting('')})
    return ()=>{ctl.abort();if(!tryRequest.current)setWaiting('')}
  },[shown,base,sign])
  const {selected=[],lock=[],flexible=[]}=prefs
  useEffect(()=>()=>{tryRequest.current?.abort()},[sign,cursor.step])
  async function run(operation,useModel=false,values={}) {
    if(!view||waiting||view.sign!==sign)return
    const ctl=new AbortController()
    tryRequest.current=ctl
    const message=useModel?'本机整批试算后请 AI 评议候选…':'正在核对整批取值与结构还原…'
    setWaiting(message)
    setError('')
    try {
      const data=await previewRequest(base+'/try',{
        ...payload,basis:view.basis,selected,lock,flexible,bridge:prefs.bridge||[],operation,use_model:useModel,...values,
      },ctl.signal,phase=>{
        if(tryRequest.current===ctl&&!ctl.signal.aborted)setWaiting(phase||message)
      })
      if(!ctl.signal.aborted)setResult({...data,sign,basis:view.basis,omit:values.omit||[],
        previous:operation==='extend'&&result?.sign===sign?{...result,previous:null}:null})
    } catch(e) {if(!ctl.signal.aborted)setError(e.message)}
    finally {if(tryRequest.current===ctl){tryRequest.current=null;setWaiting('')}}
  }
  // A proposal choice belongs to this trial. A new trial starts fresh, and
  // going back to the preceding trial restores the exact choice.
  const rememberProposal=patch=>setResult(prior=>prior&&{...prior,panel:{...prior.panel,...patch}})
  return {rec,lines,prefs,count,rememberProposal,view:view?.sign===sign?view:null,shown,update,select,selected,lock,flexible,
    result:result?.sign===sign?result:null,waiting,error,run,stop,trying:!!tryRequest.current,
    version,handoff,transfer,leaveTransfer,locate:line=>workspace.navigate({line},{temporary:!!handoff}),back:()=>{setError('');setResult(result.previous)}}
}

export function RepresentativeTools({row,batch,navigate,drawing,locked,comparison}) {
  const {rec,lines,count,update,select,error,lock}=comparison
  const selected=lines.includes(row.line)
  const valid=!row.problems.length&&row.key
  const entries=lines.map(line=>batch.records.find(r=>r.line===line)).filter(Boolean)
  return <>
    <div className="rv-focus"><span>正在查看 <b>{row.id}</b></span>
      {!selected&&<button className="text-button" disabled={!valid||lines.length>=10}
        title={lines.length>=10?'最多选择 10 条，请先移出一条':undefined}
        onClick={()=>select(toggle(lines,row.line))}>加入 {row.id}</button>}
    </div>
    <button className={'button '+(lines.length>1?'primary':'secondary')} disabled={!lines.length} onClick={()=>update({lines,open:true})}>
      <GitCompareArrows size={16}/>比较代表分子 · {lines.length}</button>
    <button className={'button '+(lines.length>1?'secondary':'primary')} disabled={locked||!valid} onClick={()=>drawing.current.openCanvas(row)}>
      <ScanLine size={16}/>在 {row.id} 上框选母核</button>
    <div className="v2-row"><h3>代表分子</h3>
      <select aria-label="推荐数量" value={count} disabled={!!lock.length} onChange={e=>select(undefined,{count:Number(e.target.value)})}>
        {Array.from({length:10},(_,i)=><option key={i} value={i+1}>推荐 {i+1} 条</option>)}
      </select></div>
    {error&&<p role="alert">{error}</p>}
    {!rec&&!error&&<Busy>正在选择代表分子…</Busy>}
    {entries.length>1&&<label className="v2-row">基准分子
      <select value={lines[0]} disabled={!!lock.length}
        onChange={e=>{const line=Number(e.target.value);select([line,...lines.filter(l=>l!==line)])}}>
        {entries.map(item=><option key={item.line} value={item.line}>{item.id}</option>)}
      </select></label>}
    <div className="rv-chips">
      {entries.map((item,i)=><div className="rv-chip" key={item.line}>
        <button className="v2-plain" aria-pressed={row.line===item.line} onClick={()=>navigate({line:item.line})}>
          <strong>{item.id}</strong><small>{i===0?'基准 · ':''}{rec?.points.find(p=>p.line===item.line)?.reason||'手动选入'}</small>
        </button>
        <button className="v2-plain" aria-label={'移出 '+item.id} disabled={i===0&&!!lock.length}
          onClick={()=>select(toggle(lines,item.line))}><X size={14}/></button>
      </div>)}
    </div>
    <div className="rv-actions">
      {(!selected||lines.length>1)&&<button className="text-button" disabled={!valid||!!lock.length&&lines[0]!==row.line} onClick={()=>select([row.line])}>仅选当前</button>}
      {rec&&JSON.stringify(lines)!==JSON.stringify(rec.points.map(p=>p.line))&&
        <button className="text-button" disabled={!!lock.length} onClick={()=>select(undefined)}>恢复推荐</button>}
    </div>
    {rec&&<details className="rv-evidence"><summary>为什么推荐这些分子</summary>
      <p>按不同结构计算指纹相似度并兼顾骨架和特殊连接。同一结构只占一个推荐位。</p>
      {entries.map(item=>{
        const p=rec.points.find(point=>point.line===item.line)
        return <p key={item.line}><b>{item.id}</b> · {p?<>{p.reason} · 平均相似度 {p.centrality.toFixed(2)}
          {p.same_scaffold?' · 同骨架 '+p.same_scaffold+' 种结构':''}{p.copies>1?' · 原始编号 '+p.copies+' 条':''}</>:'手动选入'}</p>
      })}
    </details>}
    <small>整批试算 · {batch.records.length} 条{lock.length>0&&' · 更换基准前请先解除锁定'}</small>
  </>
}

function Graph({item,reference,active,comparison,overlay,hoverRing,setHoverRing}) {
  const {update,selected,lock,flexible,waiting}=comparison
  const {events,rectangle,dragged}=useBoxSelection(reference&&!waiting,item.atoms,indices=>update({selected:indices}))
  const hit=(idx)=>{if(!waiting&&idx!=null&&!dragged.current)update({selected:toggle(selected,idx)})}
  const corresponding=item.atoms.find(a=>(reference?a.i:a.ref)===active)
  const live=corresponding?corresponding.symbol+(corresponding.h?'H'+(corresponding.h===1?'':corresponding.h):''):'无对应'
  return <div className="rv-graph">
    <svg viewBox="0 0 600 340" aria-label={'对齐结构 '+item.id} {...events}>
      <image width="600" height="340" href={'data:image/png;base64,'+item.image}/>
      {reference&&item.rings.map((ring,i)=>{
        const preview=hoverRing===ring
        const chosen=ring.every(a=>selected.includes(a))
        return <polygon key={i} className={'rv-ring'+(preview?' preview':chosen?' chosen':'')}
          points={ring.map(k=>item.atoms[k].x+','+item.atoms[k].y).join(' ')}
          onPointerEnter={()=>setHoverRing(ring)} onPointerLeave={()=>setHoverRing(null)}
          onClick={()=>{if(!waiting&&!dragged.current)update({selected:ring})}}>
          <title>选中环 {i+1}</title>
        </polygon>
      })}
      {overlay?.boundary?.map(([a,b])=>{
        const from=item.atoms[a-1],to=item.atoms[b-1]
        return <line key={a+'-'+b} className="rv-cut" x1={from.x} y1={from.y} x2={to.x} y2={to.y}/>
      })}
      {reference&&item.bonds.map(b=>{
        const a=item.atoms[b.a],z=item.atoms[b.b]
        if(b.ring||!b.single)return selected.includes(b.a)!==selected.includes(b.b)?
          <line key={b.i} className="rv-invalid" x1={a.x} y1={a.y} x2={z.x} y2={z.y}/>:null
        return <line key={b.i} className="rv-edge" x1={a.x} y1={a.y} x2={z.x} y2={z.y} strokeWidth="14"
          onClick={()=>!waiting&&!dragged.current&&update({selected:[b.a,b.b]})}><title>选择切分键 {b.a+1}—{b.b+1}</title></line>
      })}
      {item.atoms.map(a=>{
        const k=reference?a.i:a.ref
        const chosen=selected.includes(k)
        const mark=overlay?.x_atoms?.includes(a.i+1)?'X':overlay?.moves?.find(m=>m.atom===a.i&&m.kind==='R')?.kind
        return <g key={a.i} transform={'translate('+a.x+' '+a.y+')'} className={k!=null?'rv-target':''}
          role={k!=null?'button':undefined} aria-label={'分子 '+item.id+' 原子 '+(a.i+1)+' '+a.symbol}
          aria-pressed={chosen} tabIndex={k!=null?0:undefined} onClick={()=>hit(k)}
          onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();dragged.current=false;hit(k)}}}>
          <title>原子 {a.i+1} · {a.symbol} · {k!=null?kinds[a.kind]:'无共同位置'}</title>
          {lock.includes(k)&&<circle r="17" fill="none" stroke={flexible.includes(k)?'#1773cf':'#193a4e'} strokeDasharray="5 3" strokeWidth="3"/>}
          <circle r="13" stroke={chosen?'#045b49':'none'} strokeWidth="3" fill={chosen?'#169b7420':'transparent'}/>
          {mark&&<circle className="rv-change" r="14"/>}
          {(chosen||mark)&&<text y="-19" fontSize="16" textAnchor="middle" fill={mark?'#944002':'#064b40'} stroke="white" strokeWidth="4" paintOrder="stroke">
            {mark?mark+' · '+(a.i+1):k+1}</text>}
        </g>
      })}
      {rectangle&&<rect className="rv-box" {...rectangle}/>}
    </svg>
    {active!=null&&<small>基准原子 {active+1} · {live}{corresponding?' · '+kinds[corresponding.kind]:''}</small>}
  </div>
}

function Proposals({result,drawing,locked,total,comparison,inspect,onOverlay}) {
  const {dismissed=[],picked,tip,all=false}=result.panel||{}
  const remember=comparison.rememberProposal
  const options=result.proposals.filter(o=>!dismissed.includes(o.id))
  const agent=result.agent
  const current=options.find(o=>o.id===picked)||options.find(o=>o.id===agent?.action)||options[0]
  useEffect(()=>{onOverlay(current);return ()=>onOverlay(null)},[current,onOverlay])
  const usable=current?current.ready_ids.length+current.review_ids.length:0
  const partial=usable>0&&usable<total
  const narrow=current&&current.unresolved.length-current.deferred.length>current.matched.length+current.ambiguous.length
  const needsCore=narrow&&result.proposals.every(o=>o.matched.length+o.ambiguous.length<=1)
  const parent=result.proposals.find(o=>o.id===current?.parent)
  const visible=all?options:options.slice(0,3)
  if(current&&!visible.includes(current))visible.push(current)
  const choose=(id,origin=null)=>remember({dismissed:dismissed.filter(item=>item!==id),picked:id,tip:origin})
  const revisit=id=>choose(id,tip||current)
  return <section className="rv-review" aria-label="整批变量试算">
    <div className="v2-row"><h3>整批试算 · {total} 条输入</h3>
      {!partial&&!narrow&&<button className="text-button" onClick={()=>comparison.update({})}>取消试算</button>}</div>
    {needsCore&&<small className="v2-warn">当前母核只能匹配少数分子。可重新选取要保留的环，或返回自动生成按系列分组。</small>}
    {result.previous&&<button className="text-button" onClick={comparison.back}>返回上次试算</button>}
    {result.read_only&&<p className="v2-warn">只读对照 · {result.read_only}</p>}
    {agent&&<p className="rv-ai">{agent.warning||<>AI 建议先核对带星标的方案。{agent.reason}</>}</p>}
    {agent?.previous&&<p>已验证后续动作 {agent.next}，保留上一步还原的分子，新增 {asList(agent.gained)}。
      <button className="text-button" onClick={()=>remember({dismissed:[],picked:agent.previous})}>对照前一步</button></p>}
    {agent?.followup_warning&&<p className="v2-warn">{agent.followup_warning}</p>}
    {agent?.trace?.length>1&&<details open><summary>逐轮核对</summary>{agent.trace.map(t=>
      <p key={t.turn}>第 {t.turn} 轮 · {t.move} · 新增 {asList(t.gained)} · 待处理 {t.remaining} 条
        <button className="text-button" onClick={()=>remember({dismissed:[],picked:t.action})}>查看此轮</button></p>)}</details>}
    {agent?.stopped&&<p className="v2-warn">后续动作 {agent.next} 未采用。{agent.stopped}</p>}
    {!!result.invalid.length&&<p className="v2-warn">输入异常行 {asList(result.invalid)}，未计入匹配。</p>}
    {result.limited&&<p className="v2-warn">达到搜索上限，仅列出已算完的候选。</p>}
    {!options.length&&result.boundary?.issues.length>0&&<BoundaryGuide boundary={result.boundary} comparison={comparison}/>}
    {!!result.rejected.length&&<details open={!options.length}>
      <summary>未采用的动作与约束冲突 · {result.rejected.length}</summary>
      {result.rejected.map((issue,i)=><p key={i}>{issue.reason}。{issue.conflict}</p>)}
    </details>}
    {!options.length&&!dismissed.length&&!result.boundary?.options.length&&
      <p>没有可用建议。可保留选区并指定切口，或返回画布调整。</p>}
    {dismissed.length>0&&<button className="text-button" onClick={()=>remember({dismissed:[]})}>显示已略过的 {dismissed.length} 项</button>}
    {current&&<>
      <div className="rv-choice">
        {visible.map(o=><button key={o.id} aria-pressed={o===current} onClick={()=>choose(o.id)}>
          {agent?.action===o.id?'★ ':''}{result.proposals.indexOf(o)+1} · {o.operation==='refine'?o.labels.join(' + '):codes[o.operation]} <b>{o.matched.length}/{total}</b>
        </button>)}
        {options.length>3&&<button onClick={()=>remember({all:!all})}>{all?'收起':'全部 '+options.length+' 项'}</button>}
      </div>
      <TrialStats current={current}/>
      <BatchReview key={current.id} review={current.review}/>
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
      <IterationReview {...{result,current,parent,comparison,tip}} choose={revisit}/>
      <TrialDetails {...{result,current,parent,inspect}} full={comparison.lines.length>=10}/>
      {!result.read_only&&current.pins.length>0&&<p>保存时将锁定本次采用的分子。</p>}
      <div className="rv-actions">
        {(partial||narrow)&&<button className={'button small '+(narrow?'primary':'secondary')} onClick={()=>comparison.update(needsCore&&!comparison.lock.length?{selected:[]}:{})}>{needsCore&&!comparison.lock.length?'重新选母核':'返回调整母核'}</button>}
        <button className={'button '+(partial||narrow?'secondary':'primary')} disabled={locked||!!result.read_only||!usable}
          onClick={()=>drawing.current.openFormula({...current.group,name:'代表分子试算'},true,current.pins)}>{partial?'预览可拆分的 '+usable+' 条':'带入整批匹配'}</button>
        <button className="text-button" onClick={()=>remember({tip:null,dismissed:[...dismissed,current.id]})}>略过此项</button>
      </div>
    </>}
  </section>
}

export function Comparison({comparison,batch,drawing,locked,row,recovery}) {
  const {rec,lines,view,waiting,selected,lock,flexible,prefs,select,update,error,run,result}=comparison
  const [rounds,setRounds]=useState(1)
  const reference=view?.views[0]
  const [hoverRing,setHoverRing]=useState(null)
  const active=selected.at(-1)
  const right=useRef()
  const tiles=useRef()
  const [focusLine,setFocusLine]=useState(null)
  const [overlay,setOverlay]=useState(null)
  function focusTile(line){
    const tile=tiles.current?.querySelector('[data-line="'+line+'"]')
    tile?.scrollIntoView({block:'nearest'})
    tile?.focus({preventScroll:true})
  }
  function inspect(id){
    const line=batch.records.find(row=>row.id===id&&!row.problems.length)?.line
    if(!line)return
    if(lines.includes(line))return focusTile(line)
    if(lines.length>=10){
      comparison.locate(line)
      return update({open:false})
    }
    setFocusLine(line)
    select([...lines,line],{open:true})
  }
  useEffect(()=>{
    if(view&&focusLine){focusTile(focusLine);setFocusLine(null)}
  },[view,focusLine])
  useEffect(()=>{if(result||waiting||error)right.current?.scrollTo({top:0})},[result,waiting,error])
  return <div className="rv-layout">
    <section className="v2-panel rv-board">
      <div className="v2-row">
        <button className="v2-plain" onClick={()=>update({open:false})}><ArrowLeft size={15}/> 调整代表分子</button>
        {comparison.version&&row?.key&&!row.problems.length&&!lines.includes(row.line)&&
          !comparison.version.revision.data.groups.some(g=>Object.hasOwn(g.assignments,row.id))&&
          <button className="v2-plain" disabled={!!waiting} onClick={()=>inspect(row.id)}>
            {lines.length<10?'加入未匹配的 '+row.id+' 比较':'调整选择以比较 '+row.id}</button>}
        <div className="rv-legend">{Object.entries(kinds).map(([k,v])=><span key={k} className={k}>{v}</span>)}</div>
      </div>
      {comparison.handoff&&<small>来自{comparison.handoff.source} · 尚未采用自动方案</small>}
      {!!prefs.transferLines?.length&&<details><summary>自动方案待处理 {prefs.transferLines.length} 条 · 当前对齐 {lines.length} 条</summary>
        {lines.length>=10&&<small>代表图已满，请先调整选图。</small>}
        {prefs.transferLines.map(line=><button className="rv-pill" key={line} aria-pressed={lines.includes(line)}
          disabled={!!waiting||lines.includes(line)||lines.length>=10} onClick={()=>select([...lines,line],{open:true})}>
          {batch.records.find(r=>r.line===line)?.id}</button>)}
      </details>}
      {view?.message&&<p className="v2-warn">{view.message}</p>}
      {!!view?.nearby?.length&&<div className="v2-row">
        <button className="rv-pill" disabled={!!waiting}
          onClick={()=>select(view.nearby,{open:true,priorLines:prefs.priorLines||lines})}>比较与基准相近的 {view.nearby.length} 条</button>
        <small>仅调整代表图，试算仍核对全部有效分子。</small>
      </div>}
      {prefs.priorLines?.[0]===lines[0]&&prefs.priorLines?.length>lines.length&&
        <button className="rv-pill" disabled={!!waiting}
          onClick={()=>select(prefs.priorLines,{open:true,priorLines:null})}>恢复原对齐清单</button>}
      {view&&lock.length>0&&<small>虚线为锁定区域，更换基准前请先解除锁定。</small>}
      <div className="rv-tiles" ref={tiles}>
        {view?.views.map((item,i)=><article key={item.line} data-line={item.line} tabIndex={-1}>
          <div className="v2-row">
            <b>{i===0?'基准 · ':''}{item.id}</b>
            {item.options>1&&<select aria-label={'调整 '+item.id+' 的对应位置'} value={item.option} disabled={!!waiting}
              onChange={e=>update({alternatives:{...prefs.alternatives,[item.line]:Number(e.target.value)}})}>
              {Array.from({length:item.options},(_,n)=><option value={n} key={n}>对应 {n+1} / {item.options}</option>)}
            </select>}
            {i>0&&<button className="text-button" disabled={!!waiting||!!lock.length}
              onClick={()=>select([item.line,...lines.filter(l=>l!==item.line)],{open:true})}>设为基准</button>}
          </div>
          <Graph reference={i===0} overlay={i===0&&result&&!waiting?overlay:null} {...{item,active,comparison,hoverRing,setHoverRing}}/>
          {!i&&result&&!waiting&&!!(overlay?.boundary?.length||overlay?.x_atoms?.length||overlay?.moves?.length)&&
            <div className="rv-delta">橙色虚线标切口，橙圈标变化位置。数字为基准图原子号。</div>}
          <div className="rv-delta">{item.description.join('；')}</div>
        </article>)}
      </div>
    </section>
    <aside className="v2-panel rv-inspector" ref={right}>
      <div className="rv-recovery">{recovery}</div>
      {waiting&&<Busy>{waiting}</Busy>}
      {waiting&&comparison.trying&&<button className="text-button" onClick={comparison.stop}>停止等待，保留选区</button>}
      {error&&<p role="alert">{error}</p>}
      {reference&&result&&!waiting&&<Proposals key={JSON.stringify([result.omit,result.proposals.map(o=>o.id)])} {...{result,drawing,locked,comparison,inspect}} onOverlay={setOverlay} total={batch.records.length}/>}
      {reference&&<fieldset disabled={!!waiting}>
        <h3>在基准图上指定位置</h3>
        <p>点环内选整环，或框选原子、点非环单键。</p>
        <HistoryLocks version={comparison.version}/>
        <div className="rv-actions">
          {reference.rings.map((ring,i)=><button key={i} className="rv-pill" aria-pressed={ring.every(a=>selected.includes(a))}
            onPointerEnter={()=>setHoverRing(ring)} onPointerLeave={()=>setHoverRing(null)}
            onFocus={()=>setHoverRing(ring)} onBlur={()=>setHoverRing(null)}
            onClick={()=>update({selected:ring})}>选中环 {i+1}</button>)}
          <button className="rv-pill" disabled={!view.common.length} onClick={()=>update({selected:view.common})}>共同结构</button>
          {selected.length>0&&<button className="text-button" onClick={()=>update({selected:[]})}>清空选区</button>}
        </div>
        <small>{selected.length?'已选 '+selected.length+' 个原子 · '+asList(selected.map(i=>i+1)):'选中原子后可锁定或设置变量'}</small>
        <SelectionHints {...{comparison,reference}}/>
        {lock.length?<div className="rv-pinned">
          <b><LockKeyhole size={14}/> {flexible.length||prefs.bridge?.length?'保留拓扑':'完全锁定'} · {lock.length} 个原子</b>
          <p>允许 X 变化的原子 · {asList(flexible.map(i=>i+1))}</p>
          <small>同一位置只能指定一种变化。要更换类型，先恢复完全锁定。</small>
          <button className="text-button" disabled={!selected.length||selected.some(i=>!lock.includes(i)||prefs.bridge?.includes(i))}
            onClick={()=>update({flexible:[...new Set([...flexible,...selected])]})}>允许选中位置设 X</button>
          <button className="text-button" disabled={!selected.length||selected.some(i=>!lock.includes(i)||flexible.includes(i))}
            onClick={()=>update({bridge:selected})}>允许选中环内链设 L 或可变链长</button>
          {!!prefs.bridge?.length&&<p>保留两端的环内链 · {asList(prefs.bridge.map(i=>i+1))}</p>}
          {(flexible.length>0||!!prefs.bridge?.length)&&<button className="text-button" onClick={()=>update({flexible:[],bridge:[]})}>恢复完全锁定</button>}
          <button className="text-button" onClick={()=>update({lock:[],flexible:[],bridge:[]})}>解除本次锁定</button>
        </div>:selected.length>0&&<button className="button secondary"
          onClick={()=>update({lock:selected,selected:[],flexible:[]})}><LockKeyhole size={15}/>完全锁定选区</button>}
        {selected.length>0&&<div className="rv-actions">
          {[['keep','按此母核试拆'],['cut','在此键切分'],['atom','设为 X'],['link','设为 L'],['length','可变链长'],['ring','环变量']].map(([op,label])=>
            <button className="rv-pill" key={op} disabled={!selected.length||(op==='cut'&&selected.length!==2)} onClick={()=>run(op)}>{label}</button>)}
        </div>}
        <div className="rv-next">
          <button className="button primary" onClick={()=>run('suggest')}><Check size={16}/>生成变量建议</button>
          {rec?.agent&&<button className="button ai" onClick={()=>run('suggest',true,{rounds})}>
            <Sparkles size={16}/>请 AI 比较候选</button>}
          {rec?.agent&&<details className="rv-settings"><summary>评议设置</summary><label>外部评议上限 <select value={rounds} onChange={e=>setRounds(Number(e.target.value))}>
            {[1,2,3].map(n=><option key={n} value={n}>{n} 轮</option>)}</select></label></details>}
          {selected.length>0&&<small>整批建议会保留手选原子。若只想指定一个切口，请用「在此键切分」。</small>}
          {rec?.agent&&<small>AI 仅向 WorkBuddy 发送候选动作、原子及键序号和汇总数量，不含结构图或原编号。</small>}
        </div>
      </fieldset>}
    </aside>
  </div>
}

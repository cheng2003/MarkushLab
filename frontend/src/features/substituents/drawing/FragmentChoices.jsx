import React, { useEffect, useMemo, useRef, useState } from 'react'
import {EvidenceSites} from './NetworkCheck'
import {BondLayer,Diagram,Highlight,bondNames,palette} from './CutDiagram'
import './FragmentChoices.css'
import {cutEndpoints,comparisonLabels,togglePin} from './cutComparisonText'
import {
  eligibility,
  joinGallery,
  previewScope,
  replacementScope,
  resolveFragments,
  replayable,
  sourceCut,
  sourceState,
  revisedSource,
} from './previewTasks'
export {resolveFragments} from './previewTasks'

/** @type {Partial<Record<string, string>>} */
const evidenceReasons={
  search_limited:'搜索未完成', ambiguous_assignment:'归属不唯一', unsplit:'已定位，待拆分', no_cut:'未找到可用切口',
  projection_failed:'无法确定原子对应关系', confirmation_required:'需要单独确认', chain_domain:'链长超出范围',
  calculation_failed:'计算未完成', mapping:'连接位置待核对', sub_definition_review:'子定义待核对',
  competing_regions:'区域划分不唯一', multiple_landings:'有多个连接位置',
  alignment_limit:'达到比对上限', template_mismatch:'与当前通式不符',
  missing_evidence:'缺少完整证据', partial_evidence:'证据不完整', protected:'原有分配受保护',
  out_of_scope:'不在允许组合内', source_mismatch:'来源与原结构不符',
}

/** @type {Partial<Record<string, string>>} */
const reasons={
  available:'可用', protected:'锁定或受保护', previous:'保留原有选择', adopted:'已采用',
  manual:'保留单独选择', held:'已暂不采用', excluded:'已排除', undo:'已撤回',
  mapping:'连接位置不唯一', review:'待核对', rebuild:'无法完整回拼', conflict:'与其他选择不兼容',
  different:'不适用此切口', waiting:'还需选择关联片段',
}

export const groupName=f=>f.labels.join(f.topology==='branch'||f.topology==='joint'?'、':'—')
const description=s=>s.atoms.length?s.atoms.length+' 个原子':s.kind==='hydrogen'?'氢':
  s.kind==='double_bond'?'双键直连':s.kind==='triple_bond'?'三键直连':'单键直连'
const summary=(item,cut)=>cut.segments.map((s,i)=>item.labels[i]+' '+description(s)).join(' · ')
const contains=(cut,bond)=>cut.bonds.some(b=>b.bond===bond)

export function portList(item,row){
  if(!item.structure)return ''
  const ports=row.ports||[]
  if(row.ring){
    const ends=row.ring.outside?.filter(p=>p.label).map(p=>'*A'+p.map+' 接 '+p.label+' 侧')||[]
    return row.ring.label+' · '+(ends.join('　')||'波浪线接其余母核')
  }
  return ports.map((p,i)=>{
    const site=item.labels[item.sites.indexOf(p.slot)]
    const order=bondNames[item.ends?.[i]?.order||item.order]
    return '*A'+(p.port||i+1)+' 接母核'+(site?' · '+site:'')+(order&&order!=='单键'?' '+order:'')
  }).join('　')
}

function variablePorts(item,s,layout){
  return (layout[s.site]||[]).map(p=>{
    const target=item.labels[item.sites.indexOf(p.target)]||p.target
    return '*'+p.port+' 接'+(target==='骨架'?'母核':target)
  }).join('　')
}

export function SegmentFigures({item,cut,layout,notify,inspect}){
  return <div className="fc-parts">
    {cut.segments.map((s,i)=><div key={s.site} data-site={s.site} data-atoms={s.atoms.join(',')}
      style={{borderTopColor:palette[i%palette.length]}}>
      <strong style={{color:palette[i%palette.length]}}>{item.labels[i]} · {description(s)}</strong>
      <Diagram mode="segment" alt={item.labels[i]+' 的拆出结构'} value={s.value} onInspect={inspect}
        onStatus={state=>notify?.(s.site,state)}/>
      <small>{variablePorts(item,s,layout).split('　').map((port,i)=><span key={i}>{port}</span>)}</small>
    </div>)}
  </div>
}

export function Source({item,row,record,cut,original}){
  const [position,setPosition]=useState(null)
  const positions=row.equivalent_maps
  const mapping=positions?.includes(position)?position:positions?.[0]||row
  const anchors=[...new Set(mapping.ports?.map(p=>p.anchor)||[])]
  const parts=cut?cut.segments.map(s=>({...s,atoms:s.atoms.map(i=>mapping.atom_map[i]).filter(a=>a!=null)})):
    [{atoms:mapping.atom_map?.filter(a=>a!=null)||[]}]
  const details=cut?.bonds.map(b=>b.atoms.map(a=>mapping.atom_map[a]??mapping.ports.find(p=>p.bond===mapping.bond_map[b.bond])?.anchor))
  return <div className="fc-compare">
    <strong>原分子 {row.id}</strong>　<span>粉色标出连接端{anchors.length?' · 原子 '+anchors.map(a=>a+1).join('、'):''}</span>
    {positions?.length>0&&<div className="ws-buttons">
      <small>同一环有两种等价定位，切换只改变高亮。</small>
      {positions.map((view,i)=><button type="button" key={i} className="ws-pill"
        aria-pressed={view===mapping} onClick={()=>setPosition(view)}>
        定位 {i+1} · {view.ports.map(p=>item.labels[item.sites.indexOf(p.slot)]+' → 原子 '+(p.anchor+1)).join('、')}
      </button>)}
    </div>}
    {record&&<Diagram key={row.id} alt={'原分子 '+row.id} mode="source" value={record.raw||record.key} zoom>
      {map=><Highlight catalog={map} parts={[...parts,{atoms:anchors,color:'#de3c72'}]}/>}
    </Diagram>}
    {row.orientation==='equivalent'&&<small>两个端点等价，可对照原图核实方向。</small>}
    {details?.length>0&&<small>{original?'原切口':'预览切口'} · 原图原子 {details.map(pair=>pair.map(a=>a+1).join('–')).join('、')}（从 1 编号）</small>}
  </div>
}

// A saved gallery contains only real sources. An active preview can also
// supply the narrower list of sources still available for this fragment.
function gallerySources({openIds,rows}){
  const ids=openIds?.size?[...openIds]:rows.map(r=>r.id)
  return ids.length+(openIds?.size?' 条待选':' 条')+' · '+ids.slice(0,2).join('、')+(ids.length>2?' 等':'')
}

export function Gallery({items,item,show}){
  const [failed,setFailed]=useState(new Set())
  function note(id,state){
    setFailed(current=>{
      if(current.has(id)===(state==='failed'))return current
      const next=new Set(current)
      if(state==='failed')next.add(id)
      else next.delete(id)
      return next
    })
  }
  const [limit,setLimit]=useState(20)
  const last=useRef(null)
  const rail=useRef(null)
  useEffect(()=>{
    if(!last.current)return
    const observer=new IntersectionObserver(([entry])=>{
      if(entry.isIntersecting)setLimit(n=>n+20)
    },{root:rail.current,rootMargin:'220px'})
    observer.observe(last.current)
    return ()=>observer.disconnect()
  },[limit,items.length])
  useEffect(()=>{
    const i=items.findIndex(f=>f.id===item.id)
    if(i>=limit)setLimit(i+20)
    const list=rail.current,node=list.querySelector('[aria-current=true]')
    if(!node)return
    const y=node.getBoundingClientRect().top-list.getBoundingClientRect().top
    if(y<0||y+node.offsetHeight>list.clientHeight)list.scrollTop+=y
  },[item.id,limit])
  return <div className="fc-rail" ref={rail} aria-label="完整片段列表">
    {items.slice(0,limit).map(f=><div className="fc-thumb" key={f.id} aria-current={f.id===item.id} data-id={f.id}>
      <button type="button" aria-label={groupName(f)+' · '+f.rows.length+' 条 · 示例 '+f.rows[0].id}
        onClick={()=>show(f)}><b>{groupName(f)}</b><span>{failed.has(f.id)?'待核对':f.state}</span></button>
      {f.rows[0].ring_pending?<small>环图待核对</small>:f.structure?
        <Diagram alt={groupName(f)+' 完整片段 · '+f.rows[0].id} value={f.rows[0].ring?.figure||f.structure}
        onStatus={state=>note(f.id,state)} onInspect={()=>show(f,true)}/>:<small>{f.condition||'证据不足，待核对'}</small>}
      <small>{gallerySources(f)}</small>
    </div>)}
    {items.length>limit&&<span ref={last}>继续载入结构图…</span>}
  </div>
}

function ImpactRows({item,cut,groups,choices,inspect,canReview,onSingle,busy,descriptions,sourceLabel}){
  const rows=new Map(item.rows.map(row=>[row.id,row]))
  const describe=c=>c?.bonds.length?'键 '+c.bonds.map(b=>b.bond+1).join(' + '):'端点归属'
  return <div className="fc-impact-rows">
    {[...groups].map(([state,values])=><section key={state}>
      <b>{reasons[state]} {values.length} 条</b>
      {values.map(id=>{
        const row=rows.get(id)
        const prior=sourceCut(item,row,choices,state)
        const before=prior?describe(prior):['protected','previous','manual','adopted'].includes(state)?'原切口未唯一定位':'未确定'
        const after=state==='available'?'拟用 '+describe(cut):state==='waiting'?'暂选 '+describe(cut)+'，需联选':'跳过，保持原状'
        return <div className="fc-impact-row" key={id} data-id={id} data-state={state}>
          <button type="button" className="text-button" onClick={()=>inspect(id)} aria-label={id+' 对照原图'}>{id} · 第 {row.line} 行</button>
          {revisedSource(row,state)
            ? <><span>{reasons[state]}</span><span>跳过本次批选</span></>
            : <><span>{state!=='available'&&sourceLabel(row)+' · '}原有 {before}</span><span title={state==='available'?descriptions.get(cut.id):undefined}>{after}</span></>}
          {canReview(id)&&row.state!=='protected'&&<button type="button" disabled={busy} className="text-button"
            onClick={()=>onSingle(id)}>单独调整 {id}</button>}
        </div>
      })}
    </section>)}
  </div>
}

// Only filter verified complete assignments. Different partitions can use the
// same physical bond (implicit H or a zero-length connector).
function Detail({item,focused,hasNext,model,held,busy,choices,records,canReview,onSingle,apply,revise,inspectInitially,initialCut}){
  const chosen=model.chosen.get(item.id)
  const [selected,setSelected]=useState(initialCut||'')
  const [showImpact,setShowImpact]=useState(false)
  const [pins,setPins]=useState([])
  const [all,setAll]=useState(false)
  const [catalog,setCatalog]=useState(null)
  const [conflict,setConflict]=useState('')
  const [replace,setReplace]=useState(null)
  const [compare,setCompare]=useState(!!inspectInitially)
  const [source,setSource]=useState(typeof inspectInitially==='string'?inspectInitially:'')
  const [ready,setReady]=useState({})
  const row=item.rows.find(r=>r.id===source)||item.rows.find(r=>r.state==='available'&&!held(r.id))||item.rows[0]
  const offered=item.cuts
  const descriptions=useMemo(()=>comparisonLabels(item,catalog),[item.cuts,item.labels,item.sites,item.topology,catalog])
  const preferred=offered.find(c=>eligibility(item,c,model,held).ids.length)||offered[0]
  const options=offered.filter(c=>pins.every(b=>contains(c,b)))
  const current=sourceState(row,held)
  const prior=sourceCut(item,row,choices,current)
  const fixed=chosen?offered.find(c=>c.id===chosen.cut):item.status!=='pending'?prior:null
  const canPick=!chosen&&item.status==='pending'
  const cut=canPick?(options.find(c=>c.id===selected)||(options.includes(preferred)?preferred:options[0])):fixed
  const {groups,ids}=cut&&canPick?eligibility(item,cut,model,held):{groups:new Map(),ids:[]}
  const waiting=groups.get('waiting')?.length||0
  const skipped=[...groups].filter(([k])=>!['available','waiting'].includes(k))
  const bonds=[...new Map(offered.flatMap(c=>c.bonds.map(b=>[b.bond,b]))).values()].sort((a,b)=>a.bond-b.bond)
  const bondNumber=b=>b.bond+1
  const label=c=>c.bonds.length?'键 '+c.bonds.map(bondNumber).join(' + '):'端点归属'
  const limit=focused?5:3
  const shown=all?[...offered]:options.slice(0,limit)
  if(cut&&!shown.includes(cut))shown.push(cut)
  const deferred=item.rows.filter(r=>r.deferred)
  const numbers=values=>values.map(n=>n+1).join('、')
  function chooseCut(c,next=pins){
    setConflict('')
    setReplace(null)
    setPins(next)
    setSelected(c?.id||'')
  }
  function pickBond({bond}){
    const next=togglePin(offered,pins,bond)
    setReplace(null)
    if(!next){
      setConflict('键 '+(bond+1)+' 与已指定的键冲突，保留键 '+numbers(pins)+'。可再点已指定的键取消。')
      return
    }
    const hits=offered.filter(c=>next.every(b=>contains(c,b)))
    const exact=hits.find(c=>c.bonds.length===next.length)
    const keepCurrent=hits.includes(cut)&&(!next.length||!exact||cut.bonds.length===next.length)
    chooseCut(keepCurrent?cut:exact||hits[0],next)
    setAll(false)
  }
  function selectPlan(c){
    const removed=pins.filter(b=>!contains(c,b))
    if(!removed.length){chooseCut(c);return}
    setConflict('')
    setReplace({cut:c,removed})
  }
  function restore(){
    chooseCut(preferred,[])
    setAll(false)
  }
  // A previously displayed plan must wait for the newly mounted images too.
  React.useLayoutEffect(()=>{
    setReady(current=>({whole:current.whole}))
  },[cut?.id])
  const original=useRef(null)
  function inspect(id){
    setSource(id);setCompare(true)
    requestAnimationFrame(()=>original.current?.scrollIntoView({block:'nearest'}))
  }
  function notify(key,state){setReady(old=>({...old,[key]:state}))}
  const complete=ready.whole==='ready'&&cut?.segments.every(s=>ready[cut.id+s.site]==='ready')
  const hasError=ready.whole==='failed'||cut?.segments.some(s=>ready[cut.id+s.site]==='failed')
  const ring=row.ring
  // A shared preview may belong to only part of this fragment's source list.
  const participating=chosen?chosen.ids.includes(row.id):canPick&&ids.includes(row.id)
  const displayed=current==='available'&&participating?cut:prior
  const originalCut=!!displayed&&(displayed.id===row.saved||displayed.id===row.previous_cut)
  function sourceLabel(r){
    const state=sourceState(r,held)
    if(state!=='available')return reasons[state]
    return reasons[model.options.has(r.id)?'adopted':model.reserved.has(r.id)?'waiting':'available']
  }
  const name=groupName(item)
  return <div className="fc-detail">
    <div className="fc-title">
      <strong>{focused&&canPick?'这段结构怎么分给 '+item.labels.join('、')+'？':name} <span className="fc-source-count">· {item.rows.length} 条来源</span></strong>
      <button type="button" className="text-button" onClick={()=>compare?setCompare(false):inspect(row.id)}>
        {compare?'收起原分子':'对照原分子'} {row.id}
      </button>
    </div>
    <div className="fc-figures">
      <div className="fc-whole">
        {row.ring_pending?<p>尚未核实本编号的完整环，请对照原分子。</p>:
          item.structure?<Diagram value={ring?.figure||item.structure} alt={name+' 完整片段'} zoom
          onMap={setCatalog} onStatus={state=>notify('whole',state)} onInspect={()=>inspect(row.id)}>
          {map=>!ring&&<BondLayer catalog={map} pins={canPick?pins:undefined} preview labels={item.labels} parts={cut?.segments} choices={canPick?bonds:cut?.bonds||[]}
            chosen={canPick?bonds.filter(b=>cut&&contains(cut,b.bond)):cut?.bonds||[]}
            disabled={()=>busy||!canPick} select={pickBond}/>}
        </Diagram>:<p>{item.condition||'缺少位置证据，请核对原分子。'}</p>}
        <small>{portList(item,row)}</small>
        {canPick&&!!bonds.length&&<small className="fc-legend">
          点键或数字试选，再点取消　<b>● 已指定</b>　<span>◌ 方案其余切口</span>　○ 可选
        </small>}
      </div>
      {cut&&<SegmentFigures key={cut.id} {...{item,cut}} layout={model.book.layout}
        notify={(key,state)=>notify(cut.id+key,state)} inspect={()=>inspect(row.id)}/>}
    </div>
    {item.topology==='joint'&&ring&&<small>{ring.configurations?.join('、')}　已按完整环显示，无需切开环内键。</small>}
    {canPick&&cut&&<div className="fc-option">
      <div className="fc-plan-tools">
        <strong role="status">{pins.length?'已指定键 '+numbers(pins)+'，仍有 '+options.length+' 种方案':'试选切法 · 尚未应用'}</strong>
        {pins.length>0&&<button type="button" className="text-button" onClick={()=>chooseCut(cut,[])}>清除点键筛选</button>}
        <button type="button" className="text-button" onClick={restore}>恢复初始方案</button>
        {offered.length>1&&<button type="button" className="text-button" aria-expanded={all} onClick={()=>setAll(!all)}>
          {all?'收起比较':'比较全部 '+offered.length+' 种'}</button>}
      </div>
      {pins.length>0&&options.length>1&&options.every(c=>label(c)===label(options[0]))&&
        <small>包含已点键的方案有 {options.length} 种，切口相同，仍需比较各变量的归属。</small>}
      {conflict&&<div className="fc-warning" role="alert">{conflict}</div>}
      {replace&&<div className="fc-warning" role="alert">
        换为{label(replace.cut)}需取消指定键 {numbers(replace.removed)}。
        <button type="button" className="text-button" onClick={()=>setReplace(null)}>保留当前选择</button>
        <button type="button" className="text-button" onClick={()=>chooseCut(replace.cut,pins.filter(b=>!replace.removed.includes(b)))}>取消冲突键并切换</button>
      </div>}
      <div className={'fc-options'+(all?' compare-all':'')}>
        {shown.map(c=>{
          const detail=descriptions.get(c.id)
          const sameBonds=offered.some(o=>o!==c&&label(o)===label(c))
          const title=label(c)+(sameBonds?' · 方案 '+(offered.indexOf(c)+1):'')
          return <button type="button" key={c.id} className="fc-plan" aria-pressed={c.id===cut.id}
            data-plan={c.id} aria-label={[title,detail,summary(item,c)].filter(Boolean).join(' · ')}
            title={summary(item,c)} onClick={()=>selectPlan(c)}>
            <b>{detail||title}</b>
            {detail&&<small>{title}</small>}
            {all&&<>
              <small>{cutEndpoints(c,catalog)}</small>
              {c.segments.map((s,i)=><small key={s.site}>
                {item.labels[i]} · {s.atoms.length?'原子 '+numbers(s.atoms):description(s)}
              </small>)}
            </>}
          </button>
        })}
      </div>
      {all&&<small>原子编号对应上方完整片段，从 1 开始。可对照原分子核实方向。</small>}
      <small>{cut.preference===true?'符合已填写的偏好。':cut.preference===false?'与填写的偏好不同，请核对。':''}
        {cut.prior>0&&'原稿有 '+cut.prior+' 条相同选择。'}{cut.opens_ring&&'涉及环内切口，请确认方向。'}</small>
      <div className="fc-impact">
        <details className="fc-source" onToggle={e=>setShowImpact(e.currentTarget.open)}>
          <summary>可用 {ids.length-waiting} 条{waiting>0&&' · 需联选 '+waiting+' 条'}{item.rows.length>ids.length&&' · 跳过 '+(item.rows.length-ids.length)+' 条'} · 查看编号或单独调整</summary>
          {showImpact&&<ImpactRows {...{item,cut,groups,choices,inspect,canReview,onSingle,busy,descriptions,sourceLabel}}/>}
        </details>
        {skipped.length>0&&<strong className="fc-kept">保留 {skipped.flatMap(([,values])=>values).slice(0,3).join('、')}{item.rows.length-ids.length>3?' 等':''}</strong>}
        <button type="button" className="button primary small fc-apply" disabled={busy||!!replace||!complete||!ids.length}
          onClick={e=>apply({fragment:item.id,cut:cut.id,ids},e,groups.get('waiting')||[])}>
          {waiting?'选择此切口':'应用此切口'}（{ids.length} 条）{waiting?' · 继续选关联片段':focused&&hasNext?' → 下一种':''}
        </button>
      </div>
      {(waiting>0||skipped.length>0)&&<div className="fc-risk-ids">
        {groups.has('available')&&<span>本次填入 {groups.get('available').join('、')}</span>}
        {waiting>0&&<span>只记录切口，尚未分配 {groups.get('waiting').join('、')}</span>}
      </div>}
      {skipped.map(([reason,values])=><div key={reason} className="fc-warning">
        {reasons[reason]}{reason==='conflict'?'，请换切法或撤销关联选择':''} · {values.slice(0,5).map(id=><button key={id} type="button" className="text-button"
          onClick={()=>inspect(id)}>{id} 查看差异</button>)}{values.length>5&&' 等 '+values.length+' 条，展开上方明细查看全部'}
      </div>)}
    </div>}
    {chosen&&<button type="button" className="text-button" disabled={busy} onClick={()=>revise(chosen)}>重新选择此片段的切口</button>}
      {(hasError || item.status === 'review') && (
        <p role="alert">
          待核对 ·{' '}
          {hasError
            ? '片段图加载失败'
            : evidenceReasons[row.reason] ||
              (row.state !== 'available' && reasons[row.state]) ||
              '未证明可用切口'}
          。请对照原分子，按编号单独核对。
        </p>
      )}
    {!!deferred.length&&<details><summary>{deferred.length} 条另有对称切法，无法唯一定位的切口未列入批选</summary>
      {deferred.map(r=>r.id).join('、')}。如需采用这些切法，请按编号单独核对。
    </details>}
    {(!canPick||!cut)&&<div className="fc-source">
      <details><summary>按编号核对或单独调整 · {item.rows.slice(0,4).map(r=>r.id).join('、')}{item.rows.length>4?' 等':''}</summary>
        <div>{item.rows.map(r=><div key={r.id}>
          <button type="button" className="text-button" onClick={()=>inspect(r.id)}>{r.id} 对照原图</button>
          <span>{sourceLabel(r)}</span>
          {canReview(r.id)&&['available','previous','mapping','review'].includes(r.state)&&
            <button type="button" className="text-button" disabled={busy} onClick={()=>onSingle(r.id)}>单独调整 {r.id}</button>}
        </div>)}</div>
      </details>
    </div>}
    {compare&&<>
      <div ref={original}><Source {...{item,row}} record={records.get(row.id)} cut={displayed} original={originalCut}/></div>
      {originalCut&&prior&&prior.id!==cut?.id&&<><strong>{row.id} 原有归属 · 保持不变</strong>
        <SegmentFigures item={item} cut={prior} layout={model.book.layout}/></>}
      {revisedSource(row,current)
        ? <p>{reasons[current]}。原图仅标出片段范围，请按编号核对本轮选择。</p>
        : !ring&&!prior&&['protected','previous','mapping'].includes(row.state)&&<p>未能唯一定位原切口，保留原记录，请按编号核对。</p>}
    </>}
  </div>
}


export default function FragmentChoices({model,tools,issues,onProblems,onSingle,held,focused,remaining,busy,changed,onReview,canReview,records,choices,site,onSite,focusGroup}){
  const {book,picks,redo}=model
  const [focus,setFocus]=useState('')
  const [restoredPlan,setRestoredPlan]=useState(null)
  const lastAction=useRef(null)
  const scopes=useRef(new Map())
  const returnFocus=useRef(null)
  const replay=redo.length?replayable(book,picks,redo.at(-1),held):null
  const [replacePrevious, setReplacePrevious] = useState(false)
  const [search,setSearch]=useState('')
  const [filterOpen,setFilterOpen]=useState(false)
  const [notice,setNotice]=useState('')
  const [done,setDone]=useState(false)
  const [inspect,setInspect]=useState(false)
  const [issue,setIssue]=useState('')
  const [expandedIssues,setExpandedIssues]=useState(false)
  const [query,setQuery]=useState('')
  const original = useMemo(() => (book ? joinGallery(book) : []), [book])
  const {
    items,
    held: scopeHold,
    available: replaceable,
  } = replacementScope(original, held, model, replacePrevious)
  const groups = useMemo(() => [...new Map(original.map((f) => [f.sites.join(','), f])).values()], [original])
  const matches=f=>site.includes(',')?site===f.sites.join(','):f.sites.includes(site)
  const scopeRows = replacePrevious ? new Set([...remaining, ...replaceable]) : remaining
  const { all, visible, pending, check, completed, pendingCount, reviewCount, other, pendingRows, sources } =
    previewScope(items, model, scopeHold, scopeRows, site)
  const [openedReview, setOpenedReview] = useState(false)
  const folded =
    onProblems &&
    !openedReview &&
    !site &&
    !remaining.size &&
    !pendingCount &&
    reviewCount > 0 &&
    !picks.length &&
    !redo.length &&
    !model.invalid &&
    !model.error
  const showBook = model.open && !folded
  const list=done?completed:[...pending,...check]
  const item=list.find(f=>f.id===focus)||list[0]
  const group = showBook ? item?.sites.join(',') || '' : ''
  useEffect(()=>{focusGroup(group?group.split(','):[])},[group,focusGroup])
  useEffect(()=>{
    if(returnFocus.current){
      setFocus(returnFocus.current.id);returnFocus.current=null
      setInspect(false);setDone(false);return
    }
    setFocus('')
    setInspect(!!site)
    setDone(!!site&&visible.length>0&&!pending.length&&!check.length)
  },[site,book])
  function locate(){
    const id=search.trim()
    if(!id)return
    const hits=visible.filter(f=>f.rows.some(r=>r.id===id))
    const found=hits.find(f=>f.status==='pending')||hits.find(f=>f.sites.length>1)||hits[0]
    if(!found){
      if(site&&all.some(f=>f.rows.some(r=>r.id===id))){
        setNotice('此编号在其他变量组，请先点全部待处理')
        return
      }
      if(canReview(id)){onReview(id);setNotice('');return}
      setNotice('未找到对应片段，请查看全部去向')
      return
    }
    setDone(completed.includes(found))
    show(found,id)
    setNotice(hits.length>1?'涉及 '+hits.length+' 组，优先显示待选片段':'')
  }
  function update(fn,refocus='',target=''){
    setReplacePrevious(false)
    fn();changed();setSearch('');setNotice('');setFocus(refocus);setDone(false);setInspect(false)
    if(target!==site){
      returnFocus.current={id:refocus}
      onSite(target)
    }
  }
  function revisit(pick,fn){
    setRestoredPlan(pick)
    update(fn,pick.fragment,scopes.current.get(pick.fragment)??site)
  }
  function advance(pick,event,waiting){
    // A second pointer event may hit the same coordinates on a newly mounted
    // button. Keep keyboard activation and explicit plan changes independent.
    const last=lastAction.current
    if(event?.detail>1||event?.detail===1&&last&&event.timeStamp-last.time<260&&
        Math.hypot(last.x-event.clientX,last.y-event.clientY)<5)return
    if (event && replacePrevious && /** @type {string[]} */ (pick.ids).some((id) => replaceable.has(id))) {
      pick = { ...pick, replace_previous: true }
    }
    const next=resolveFragments(book,[...picks,pick])
    if(!next){setNotice('当前切口与关联选择冲突，已保留原决定。');return}
    lastAction.current=event?.detail?{x:event.clientX,y:event.clientY,time:event.timeStamp}:null
    const remainingItems=all.filter(f=>f.id!==pick.fragment&&
      [...f.openIds].some(id=>!next.options.has(id)))
    const waitingIds=new Set(waiting)
    const linked=remainingItems.find(f=>[...f.openIds].some(id=>waitingIds.has(id)))
    const candidate=linked||remainingItems.find(f=>matches(f))||remainingItems[0]
    if(event)scopes.current.set(pick.fragment,site)
    setRestoredPlan(null)
    update(event?()=>model.apply(pick):()=>model.replay(held),candidate?.id||'',candidate&&matches(candidate)?site:'')
  }
  function show(f,source=false){setRestoredPlan(null);setFocus(f.id);setInspect(source)}
  const queue=all.filter(f=>f.openIds.size)
  const activeGroups=new Set(queue.map(f=>f.sites.join(',')))
  const groupKey=groups.find(matches)?.sites.join(',')||''
  const compactFilters=focused&&groups.length>3
  const showFilters=!compactFilters||filterOpen
  const hits=query.trim()?issues.filter(r=>r.id.includes(query.trim())):issues
  const activeIssue=hits.find(entry=>entry===issue)
  const issueRow=activeIssue?.source
  return <section className="fc-panel" aria-label="按完整片段选择"
    onPointerDownCapture={e=>{if(!e.target.closest('.fc-apply'))lastAction.current=null}}>
    <div className="fc-heading">
        <button
          type="button"
          className="text-button"
          aria-label="按完整片段选择"
          aria-expanded={showBook}
          onClick={() => {
            setOpenedReview(true)
            setReplacePrevious(false)
            model.setOpen(!showBook)
          }}
        >
          按片段确认
        </button>
        {folded && <span>没有可选切口 · 可查看 {reviewCount} 种待核对片段的来源</span>}
        {showBook && book && (
          <span className="fc-counts">
            待选 {pendingCount} 种
            {(!focused || remaining.size !== pendingRows.size || sources.size > pendingRows.size) &&
              ' · ' + pendingRows.size + ' 条待选'}
            {sources.size > pendingRows.size && '（共 ' + sources.size + ' 条来源）'}
            {!!reviewCount && ' · 待核对 ' + reviewCount + ' 种'}
            {site && ' · 当前筛选待选 ' + pending.length + ' 种'}
          </span>
        )}
      {!!other.length&&model.open&&book&&<button type="button" className="text-button"
        onClick={()=>onReview(other[0])}>逐类比较整套取值 · {other.length} 条</button>}
      {!model.open&&<span>查看完整结构、切口与来源</span>}
      {!!picks.length&&<span role="status">已选 {picks.length} 种 · 已填入 {model.options.size} 条
        {model.reserved.size>model.options.size&&' · 需联选 '+(model.reserved.size-model.options.size)+' 条'}</span>}
      {!!picks.length&&<button type="button" className="text-button" disabled={busy}
        onClick={()=>revisit(picks.at(-1),model.undo)}>撤销上次片段选择</button>}
      {!!redo.length&&<button type="button" className="text-button" disabled={busy||!replay}
        onClick={()=>advance(replay,null,[])}>重做片段选择</button>}
      {!!redo.length&&book&&!replay&&<span>原切口已不适用，保留当前选择。</span>}
    </div>
    {showBook&&<>
      {model.error?<p role="alert">{model.error} <button type="button" onClick={model.retry}>重新核验</button></p>
        :!book?<p role="status">正在逐条核对片段与连接位置…</p>
        :model.invalid?<p role="alert">原片段与当前候选不符。请重新预览或
          <button type="button" onClick={()=>update(model.reset)}>清除失效的片段选择</button></p>
        :<>
          <div className="fc-filters">
                {replaceable.size > 0 && (
                  <label className="check-inline">
                    <input
                      type="checkbox"
                      checked={replacePrevious}
                      disabled={busy}
                      onChange={(event) => {
                        setReplacePrevious(event.target.checked)
                        setDone(false)
                        setInspect(false)
                        setFocus('')
                      }}
                    />
                    包含上次批选（{replaceable.size} 条）
                  </label>
                )}
            {compactFilters&&<button type="button" aria-expanded={filterOpen} onClick={()=>setFilterOpen(!filterOpen)}>
              {filterOpen?'收起查找':'查编号或选变量'}{!filterOpen&&site?' · '+(groups.find(matches)?groupName(groups.find(matches)):site):''}
            </button>}
            {showFilters&&focused&&records.size>1&&<div className="fc-search">
              <input type="search" aria-label="查找完整分子编号" placeholder="输入完整编号" value={search}
                onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing){e.preventDefault();locate()}}}
                onChange={e=>{setNotice('');setSearch(e.target.value)}}/>
              <button type="button" disabled={!search.trim()} onClick={locate}>查找</button>
            </div>}
            {!!(site||done||search||notice||inspect)&&<button type="button" aria-pressed={!site&&!done} onClick={()=>{onSite('');setSearch('');setNotice('');setDone(false);show({id:''})}}>全部待处理</button>}
            {compactFilters?filterOpen&&<select value={groupKey} aria-label="查看变量组"
              onChange={e=>{onSite(e.target.value);setNotice('')}}>
              <option value="">{activeGroups.size>1?activeGroups.size+' 组待选 · ':''}全部变量组（{groups.length}）</option>
              {groups.map(f=>{
                const key=f.sites.join(',')
                const n=queue.filter(q=>q.sites.join(',')===key).length
                return <option key={key} value={key}>{groupName(f)}{n?' · 待选 '+n+' 种':''}</option>
              })}
            </select>:groups.length>1&&groups.map(f=><button type="button" key={f.sites.join(',')} aria-pressed={matches(f)}
              onClick={()=>{onSite(f.sites.join(','));setInspect(true)}}>{groupName(f)}</button>)}
            {completed.length>0&&<button type="button" className="fc-done" aria-pressed={done}
              onClick={()=>{if(done&&!pending.length&&!check.length)onSite('');setDone(!done);setFocus('');setNotice('');setInspect(false)}}>{done?'返回待处理':'查看已完成'}（{done?(pending.length+check.length||pendingCount+reviewCount):completed.length} 种片段）</button>}
            {tools}
          </div>
          {focused&&notice&&<p role="status">{notice}</p>}
          {item?<div className="fc-body">
            <Gallery items={list} item={item} show={show}/>
                  <Detail
                    key={item.id + '-' + inspect + '-' + !!model.chosen.has(item.id) + '-' + replacePrevious}
                    hasNext={pendingCount > 1}
                    {...{
                      item,
                      focused,
                      model,
                      held: scopeHold,
                      busy,
                      choices,
                      records,
                      canReview,
                      onSingle,
                    }}
                    inspectInitially={inspect}
              initialCut={restoredPlan?.fragment===item.id?restoredPlan.cut:null}
              apply={advance} revise={pick=>revisit(pick,()=>model.revise(pick))}/>
          </div>:<p>{site&&pendingCount?'此范围没有可选切口，请返回全部待处理。':other.length?'仍有待选分子，请按编号或逐类核对。':items.length?'当前范围没有待选切口。可查看已完成的结构与例外，或检查保存影响。':onProblems?<button className="text-button" type="button" onClick={onProblems}>没有可定位的完整片段，查看原因与原分子</button>:'没有可定位的完整片段，请对照原图核对。'}</p>}
          {!!issues.length&&<details className="fc-issues" onToggle={e=>setExpandedIssues(e.currentTarget.open)}>
            <summary>按编号核对位置与证据（{issues.length} 项）</summary>
            {expandedIssues&&issues.length>30&&<label>查找编号 <input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label>}
            <div>{expandedIssues&&hits.map((r,i)=><button type="button" className="text-button" key={i} onClick={()=>setIssue(r)}>
              {r.id||'编号待核对'}{r.line!=null&&' · 第 '+r.line+' 行'} · {evidenceReasons[r.reason]||'证据待核对'} · {r.entries.length} 组证据
            </button>)}</div>
            {activeIssue&&<>
              <strong title={activeIssue.reason}>{evidenceReasons[activeIssue.reason]||'原因待核对'}</strong>
              <EvidenceSites entries={activeIssue.entries}/>
              {issueRow?.key&&<Diagram key={issueRow.id} mode="source" value={issueRow.raw||issueRow.key} alt={'待核对原分子 '+issueRow.id} zoom/>}
              {issueRow&&canReview(issueRow.id)&&<button type="button" onClick={()=>onReview(issueRow.id)}>单独核对 {issueRow.id}</button>}
            </>}
          </details>}
        </>}
    </>}
  </section>
}

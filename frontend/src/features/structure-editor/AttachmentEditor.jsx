import React,{useEffect,useRef,useState} from 'react'
import {Check,MousePointerClick} from 'lucide-react'
import {api} from '../../services/api'
import {atomChoices} from '../substituents/drawing/drawingInput'
import {Mol} from '../../components/WorkbenchUi'
import './AttachmentEditor.css'

const code=end=>end.site+'-'+end.anchor
const caption=end=>end.label+' · 原位 '+end.anchor
const overlapHint='这里有多个环重叠，请点环内未重叠的区域，或用图下方的按钮指定一个环。'

// Use the full cyclic path, including atoms that cannot be substituted.
// Clip a native button to the ring so empty corners never capture clicks.
function ringStyle(points){
  const xs=points.map(p=>p.x),ys=points.map(p=>p.y)
  const x=Math.min(...xs),y=Math.min(...ys)
  const w=Math.max(...xs)-x,h=Math.max(...ys)-y
  if(!w||!h)return null
  const vertices=points.map(p=>100*(p.x-x)/w+'% '+100*(p.y-y)/h+'%')
  return {left:x+'%',top:y+'%',width:w+'%',height:h+'%',clipPath:'polygon('+vertices.join(',')+')'}
}

function AttachmentMap({view,active,targets,settings,select,toggle,chooseRing,ambiguous}){
  const point=n=>view.points[n-1]
  const other=new Set(view.ends.filter(e=>code(e)!==code(active)).flatMap(e=>settings[code(e)]||[]))
  function clickRing(event,ring){
    // A bridged system may have overlapping cycles in the 2D projection.
    // Keyboard activation identifies a specific button even in that case.
    const button=event.currentTarget
    if(event.detail&&document.elementsFromPoint(event.clientX,event.clientY).some(el=>
      el!==button&&el.parentElement===button.parentElement&&el.classList.contains('attachment-ring'))){
      ambiguous()
      return
    }
    chooseRing(ring)
  }
  return <div className="attachment-scroll">
    <div className="attachment-map">
      <img src={'data:image/svg+xml;base64,'+view.svg} alt="连接范围主图"/>
      {active.rings.map((ring,i)=>{
        const path=active.ring_paths?.[i]
        const style=path&&ringStyle(path.map(point))
        if(!style)return null
        const full=targets.length===ring.length&&ring.every(n=>targets.includes(n))
        const label=caption(active)+' · 环 '+(i+1)+' · 选择位置 '+ring.join('、')
        const Icon=full?Check:MousePointerClick
        return <button type="button" className="attachment-ring" key={code(active)+'-'+i}
          style={style} aria-label={label} title={label} aria-pressed={full}
          onClick={event=>clickRing(event,ring)}><Icon size={18} aria-hidden="true"/></button>
      })}
      {[...other].filter(n=>!active.targets.includes(n)).map(n=>
        <span className="attachment-ghost" key={n} style={{left:point(n).x+'%',top:point(n).y+'%'}}>{n}</span>)}
      {view.ends.map(end=>{
        const a=point(end.variable), b=point(end.anchor)
        return <button key={code(end)} type="button" className="attachment-bond"
          aria-label={'选择连接键 '+caption(end)} aria-pressed={code(end)===code(active)}
          title={caption(end)} style={{left:(a.x+b.x)/2+'%',top:(a.y+b.y)/2+'%',
            transform:'translate(-50%,-50%) rotate('+Math.atan2((a.y-b.y)*430,(a.x-b.x)*900)+'rad)'}}
          onClick={()=>select(end)}/>
      })}
      {active.targets.map(n=>{
        const p=point(n)
        return <button key={n} type="button" className={'attachment-point'+(active.anchor===n?' origin':'')}
          style={{left:p.x+'%',top:p.y+'%'}} aria-label={'位置 '+n+' · '+p.element}
          aria-pressed={targets.includes(n)} title={'位置 '+n+' · '+p.element+(active.anchor===n?' · 原位':'')}
          onClick={()=>toggle(n)}>{n}</button>
      })}
    </div>
  </div>
}

function PairList({ends,settings,rows,onChange}){
  const [values,setValues]=useState(()=>ends.map(end=>settings[code(end)][0]))
  const conflict=new Set(values).size!==values.length||rows.some(r=>r.every((v,i)=>v===values[i]))
  return <details className="attachment-pairs" open={rows.length>0||undefined}>
    <summary>限定位置组合 · {rows.length?'仅允许 '+rows.length+' 组':'默认允许不冲突的组合'}</summary>
    <p>如果两端只能成对移动，请逐组添加。添加后只会检查列表中的组合。</p>
    <div className="attachment-bar">
      {ends.map((end,i)=><label key={code(end)}>{caption(end)}
        <select value={values[i]} onChange={e=>setValues(values.map((v,j)=>i===j?Number(e.target.value):v))}>
          {settings[code(end)].map(n=><option key={n}>{n}</option>)}
        </select>
      </label>)}
      <button type="button" className="button secondary small" disabled={conflict||rows.length>=512}
        onClick={()=>onChange([...rows,values])}>添加此组合</button>
      {conflict&&<small>位置重复或组合已添加</small>}
    </div>
    {rows.map((row,i)=><div className="attachment-bar" key={row.join('-')}>
      {row.join(' × ')}
      <button type="button" className="text-button" onClick={()=>onChange(rows.filter((_,j)=>j!==i))}>移除组合 {i+1}</button>
    </div>)}
  </details>
}

export function AttachmentEditor({path,expectedHead,core,atoms,rule,apply,cancel}){
  const [view,setView]=useState(null)
  const [error,setError]=useState('')
  const [active,setActive]=useState(null)
  const [settings,setSettings]=useState({})
  const [pairs,setPairs]=useState([])
  const anchor=useRef(null)
  useEffect(()=>{
    const controller=new AbortController()
    anchor.current?.scrollIntoView({block:'start'})
    async function load(){
      const data=await api(path+'/sites',{method:'POST',signal:controller.signal,
        body:{expected_head:expectedHead,core,atom_choices:atomChoices(atoms)}})
      if(controller.signal.aborted)return
      const existing=rule?.basis===data.basis?rule:null
      if(rule&&!existing)setError('主图或 X 位已变化，原位点规则已停用，请重新选位。')
      setSettings(Object.fromEntries((existing?.ends||[]).map(e=>[code(e),e.targets])))
      const order=data.ends.map(end=>existing?.ends.findIndex(v=>code(v)===code(end))).filter(i=>i>=0)
      setPairs((existing?.pairs||[]).map(row=>order.map(i=>row[i])))
      setActive(data.ends.find(e=>existing?.ends.some(v=>code(v)===code(e)))||data.ends[0])
      setView(data)
    }
    load().catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,expectedHead,core,atoms,rule])
  const targets=active&&(settings[code(active)]||[active.anchor])
  const ends=view?.ends.filter(e=>settings[code(e)])||[]
  const total=pairs.length||ends.reduce((n,e)=>n*settings[code(e)].length,1)
  const invalid=ends.some(e=>!settings[code(e)].length)||total>512||ends.length>32
  function select(end){
    if(error===overlapHint)setError('')
    setActive(end)
  }
  function change(next){
    if(pairs.length){setError('已有指定组合。请先移除组合，再更改位置范围。');return}
    const values={...settings}
    if(next.length===1&&next[0]===active.anchor)delete values[code(active)]
    else values[code(active)]=[...next].sort((a,b)=>a-b)
    setSettings(values);setError('')
  }
  function submit(){
    const positions=ends.length?{basis:view.basis,ends:ends.map(e=>({site:e.site,anchor:e.anchor,targets:settings[code(e)]})),pairs}:null
    apply(view.core,positions)
  }
  return <section className="attachment-editor" aria-label="设置可变连接位点" ref={anchor}>
    <div className="attachment-bar"><strong>可变连接位点</strong>
      <button type="button" className="text-button" onClick={cancel}>取消选位</button>
    </div>
    {error&&<p role="alert" className="field-error">{error}</p>}
    {!view&&!error&&<p>正在检查可连接位置…</p>}
    {view&&!active&&<p>未找到可移动的骨架单键。请检查连接端、可取代的氢和立体标记。</p>}
    {active&&<>
      <p className="attachment-help">点<b>蓝色连接键</b>，再{active.ring_paths?.length
        ?<>点<b>环内</b>选中本环全部可用位置，或点<b>数字</b>逐个增减。</>
        :<>点<b>数字</b>逐个增减。{!active.rings.length&&'当前端没有可整选的环。'}</>}
        橙圈标记原位，每个分子中该端只连接一处。</p>
      <div className="attachment-bar">{view.ends.map(e=>
        <button type="button" key={code(e)} className="attachment-tab" aria-pressed={code(e)===code(active)}
          onClick={()=>select(e)}>{caption(e)} · {settings[code(e)]?settings[code(e)].length+' 个位置':'固定'}</button>)}</div>
      <AttachmentMap {...{view,active,targets,settings,select}} chooseRing={change}
        ambiguous={()=>setError(overlapHint)}
        toggle={n=>change(targets.includes(n)?targets.filter(v=>v!==n):[...targets,n])}/>
      <div className="attachment-bar">
        <strong>{caption(active)}</strong>
        <button type="button" className="button secondary small" onClick={()=>change([active.anchor])}>固定原位</button>
        {active.rings.map((ring,i)=><button type="button" key={i} className="button secondary small"
          onClick={()=>change(ring)}>选中{active.rings.length>1?'环 '+(i+1)+' 的':'本环'}可用位置（{ring.length}）
          {active.rings.length>1&&' '+ring.join('、')}</button>)}
        <span aria-live="polite">已选 {targets.join('、')||'无'}</span>
      </div>
      <small>深绿为当前端已选位置，浅绿为其他端已选位置。编号只用于当前主图。X 位、已占用和立体受限位置请单独核对。</small>
      {ends.map(end=><div key={code(end)}>{caption(end)} → {settings[code(end)].join('、')||'请选择位置'}</div>)}
      {ends.length>1&&ends.every(e=>settings[code(e)].length>0)&&
        <PairList key={JSON.stringify(settings)} {...{ends,settings,rows:pairs}} onChange={rows=>{setPairs(rows);setError('')}}/>}
      <div className="attachment-bar">
        <button type="button" className="button primary" disabled={invalid} onClick={submit}>
          {ends.length?'按所选位置匹配全部化合物':'按固定位置匹配'}</button>
        <span>{total>512?'组合过多，请缩小范围或限定组合':!total?'每个端至少选一处':ends.length?'最多 '+total+' 种位置组合，匹配时排除重复和冲突。':'所有连接端固定'}</span>
      </div>
    </>}
  </section>
}

export function AttachmentResults({result,choices,available}){
  const [chosen,setChosen]=useState('')
  const resolved={...result.auto_landing}
  for(const family of result.families)for(const key of family.ids){
    const item=family.options.find(o=>o.key===choices.get(key))
    if(item)resolved[key]=item.landing_id
  }
  const groups=Object.entries(result.landings).map(([id,entry])=>({...entry,id,
    ids:Object.keys(resolved).filter(key=>resolved[key]===id&&available(key))})).filter(g=>g.ids.length)
  const shown=groups.find(g=>g.id===chosen)||groups[0]
  const scope='data:image/svg+xml;base64,'+result.position_map
  const unused=Object.entries(result.landings).filter(([id])=>!groups.some(g=>g.id===id))
  return <section className="attachment-editor" aria-label="实际连接位置">
    <strong>已选 {groups.length} 种连接图 · 共核对 {Object.keys(result.landings).length} 种</strong>
    <p>主图上的键表示起始画法。保存时只列出已采用的具体连接图，未采用的位置不会自动写入正文。</p>
    {result.position_map&&<details className="attachment-pairs">
      <summary>查看整张选位图 · 未采用 {unused.length} 种连接图</summary>
      <a className="text-button" download="可变连接位点-选位范围.svg" href={scope}>下载选位范围图</a>
      <div className="attachment-scroll"><img className="attachment-scope" src={scope} alt="主图可变连接范围和允许组合"/></div>
      {unused.length>0&&<details><summary>查看未采用的位置组合</summary>
        <p>含尚未确认、已排除或没有匹配结果的位置，不能据此认定有实例。</p>
        {unused.map(([id,g])=><div key={id}>{g.title}</div>)}</details>}
    </details>}
    {shown&&<><label>查看实际连接位置
      <select value={shown.id} onChange={e=>setChosen(e.target.value)}>
        {groups.map(g=><option key={g.id} value={g.id}>{g.title} · {g.ids.length} 条</option>)}
      </select></label>
      <div className="attachment-summary">
        <Mol smiles={shown.core} xSites={result.x_sites} compact monochrome alt="实际连接图"/>
        <div><strong>{shown.title}</strong>
          {!!shown.equivalents.length&&<p>同一结构的等价位置组合另有 {shown.equivalents.map(r=>r.join('、')).join(' / ')}，无法按结构区分。</p>}
          <p>编号　{shown.ids.join('、')}</p>
        </div>
      </div>
    </>}
  </section>
}

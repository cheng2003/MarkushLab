import React,{useEffect,useMemo,useState} from 'react'
import {createPortal} from 'react-dom'
import {api} from '../../../services/api'
import {Modal} from '../../../components/WorkbenchUi'
import {Diagram,MapCache,BondLayer} from '../drawing/CutDiagram'
import {Gallery,groupName,portList,SegmentFigures,Source} from '../drawing/FragmentChoices'

// The revision is immutable. Keep different cuts of a single whole fragment
// together, and switch the ownership overlay when its source changes.
function SavedEvidence({workspace,column,identifier,variables,onLocate,fragmentSets}){
  const {root,state:{version,batch}}=workspace
  const path=root+'/revisions/'+version.revision.id+'/drawing-fragments?diagrams=true'
  const [data,setData]=useState(null)
  const [attempt,retry]=useState(0)
  const [error,setError]=useState('')
  const [focus,setFocus]=useState('')
  const [source,setSource]=useState(identifier)
  const cache=useMemo(()=>new Map(),[path])
  useEffect(()=>{
    const controller=new AbortController()
    setError('')
    api(path,{signal:controller.signal}).then(v=>{
      if(!controller.signal.aborted)setData(v)
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[path,attempt])
  const items=useMemo(()=>data?.formulas.flatMap((group,n)=>group.gallery.map(f=>({
    ...f,fragmentId:f.id,id:n+'-'+f.id,formula:group.name,layout:group.layout,
    state:f.saved?Object.keys(f.saved).length+' 种切法':f.rows[0].ring_pending?'环图待核对':f.ring&&f.rows[0].equivalent_maps?'成环复算':f.ring?'共同成环':f.kind==='not_applicable'?'不适用':'已提取',
  }))).sort((a,b)=>b.sites.length-a.sites.length||b.rows.length-a.rows.length)||[],[data])
  const covers=(f,c)=>f.formula===c?.group&&(c.joint?c.slots.every(slot=>f.sites.includes(slot)):f.sites.includes(c.slot))
  const matches=f=>covers(f,column)
  const item=items.find(f=>f.id===focus)||items.find(f=>matches(f)&&f.rows.some(r=>r.id===identifier))||
    items.find(matches)||items[0]
  const row=item?.rows.find(r=>r.id===source)||item?.rows[0]
  const target=onLocate&&item&&(matches(item)?column:variables.find(c=>covers(item,c)))
  const cut=item?.saved?.[row?.saved]
  // The matrix and Word use verified plans in the same revision, not gallery insertion order.
  const plans=fragmentSets?.find(f=>f.group===item?.formula&&f.id===item?.fragmentId)?.plans||[]
  const selectSource=id=>{setFocus(item.id);setSource(id)}
  const record=batch.id===data?.batch&&batch.records.find(r=>r.line===row?.line&&r.id===row?.id&&!r.problems?.length)
  const issues=data?.formulas.flatMap(g=>g.issues)||[]
  if(error)return <p role="alert">{error} <button type="button" onClick={()=>retry(attempt+1)}>重试读取</button></p>
  if(!data)return <p role="status">正在核对已保存的原子和切口…</p>
  return <MapCache.Provider value={cache}>
    <section className="fc-panel fc-saved">
      <div className="fc-heading">本版已分配 {data.assigned} 条 · {items.length} 种完整片段
        {data.historical&&<strong>此版本已不是当前稿</strong>}
        {data.unassigned.length>0&&<span>未分配 {data.unassigned.length} 条</span>}
      </div>
      {identifier&&!focus&&(!item||!matches(item)||row?.id!==identifier)&&
        <p role="status">未找到 {identifier} 在 {column?.label||'当前变量'} 的对应记录，请按下方实际编号核对。</p>}
      {item&&<div className="fc-body">
        <Gallery {...{items,item}} show={f=>{setFocus(f.id);setSource(f.rows[0].id)}}/>
        <div className="fc-detail" key={item.id}>
          <div className="fc-title"><strong>{item.formula} · {groupName(item)} · {item.rows.length} 条来源</strong>
            {record&&target&&<button className="text-button" onClick={()=>onLocate(row,target.key)}>
              定位 {row.id} · {target.label}</button>}
            <label>核对编号　<select value={row.id} onChange={e=>selectSource(e.target.value)}>
              {item.rows.map(r=><option key={r.id} value={r.id}>{r.id}{r.state==='protected'?' · 锁定':''}</option>)}
            </select></label>
          </div>
          <div className="fc-figures">
            <div className="fc-whole">
              {row.equivalent_maps&&<p role="status">按当前规则复算，仅供对照，未改动本版。若核对表仍分列待核，请重新匹配后确认。</p>}
              {row.ring_pending?<p>尚未核实本编号的完整环，请对照原分子。</p>:
                item.structure?<Diagram value={row.ring?.figure||item.structure} alt={groupName(item)+' 已保存完整片段'} zoom>
                {map=>cut&&<BondLayer catalog={map} preview labels={item.labels} parts={cut.segments} choices={cut.bonds}
                  chosen={cut.bonds} disabled={()=>true}/>}
              </Diagram>:<p>{item.condition||'没有已证实的片段，待核对。'}</p>}
              <small>{portList(item,row)}</small>
            </div>
            {cut&&<SegmentFigures {...{item,cut}} layout={item.layout}/>}
          </div>
          {item.sites.length>1&&!row.ring&&!cut&&item.topology!=='joint'&&<p>未能唯一定位本条切口，请对照原分子核对。</p>}
          {item.saved&&<div className="fc-options">{Object.values(item.saved).map(c=>{
            const index=plans.findIndex(plan=>plan.id===c.id)
            return {cut:c,index,rows:item.rows.filter(r=>r.saved===c.id)}
          }).sort((a,b)=>(a.index<0?Infinity:a.index)-(b.index<0?Infinity:b.index)).map(({cut:c,index,rows})=>{
            const verified=plans[index]?.sources
            const sorted=verified?.map(s=>s.id)
            const same=sorted?.length===rows.length&&rows.every(r=>sorted.includes(r.id))
            const ids=same?sorted:rows.map(r=>r.id)
            if(!ids.length)return null
            return <button className="fc-plan" type="button" key={c.id} data-cut={c.id} aria-pressed={row.saved===c.id}
              onClick={()=>selectSource(ids[0])}>{same?'切法 '+(index+1):'切口待核对'} · {ids.length} 条 · {ids.slice(0,3).join('、')}{ids.length>3?' 等':''}
              <small>{c.bonds.length?'片段键 '+c.bonds.map(b=>b.bond+1).join('、'):'端点归属'} · 切口 {c.id.slice(0,8)}</small>
            </button>
          })}</div>}
          {record?<Source {...{item,row,record,cut}} original/>:<p role="alert">本批次中无法核实原分子，请打开对应输入清单。</p>}
        </div>
      </div>}
      {!!issues.length&&<details><summary>{issues.length} 处连接位置或证据待核对</summary>
        {issues.map((r,i)=><span key={i}>{r.id} · {r.sites.join('、')}　</span>)}</details>}
    </section>
  </MapCache.Provider>
}

export function SavedFragments({workspace,column,identifier,variables,onLocate,fragmentSets}){
  const [open,setOpen]=useState(false)
  return <>
    <button type="button" className="text-button" onClick={()=>setOpen(true)}>查看完整片段与切口</button>
    {open&&createPortal(<Modal wide title="已保存的完整片段与切口" onClose={()=>setOpen(false)}>
      <SavedEvidence key={workspace.state.version.revision.id} {...{workspace,column,identifier,variables,fragmentSets}}
        onLocate={onLocate&&((row,key)=>{onLocate(row,key);setOpen(false)})}/>
    </Modal>,document.body)}
  </>
}

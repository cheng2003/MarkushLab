import Value from './VariableValue'
import React, {useEffect,useRef} from 'react'
import {LockKeyhole} from 'lucide-react'

export default function Gallery({column,active,choose,rows,byLine,current,locked}) {
  const grid=useRef(null)
  useEffect(()=>{
    const target=grid.current.querySelector('.ws-origins [aria-pressed="true"]')
    if(!target)return
    // Reveal the active source inside its own long list, without moving
    // the whole window or resetting scroll on unrelated renders.
    const list=target.parentElement
    const rect=target.getBoundingClientRect(), box=list.getBoundingClientRect()
    if(rect.top<box.top||rect.bottom>box.bottom)list.scrollTop+=rect.top-box.top
    const tile=list.parentElement.getBoundingClientRect(), frame=grid.current.getBoundingClientRect()
    if(tile.top<frame.top||tile.bottom>frame.bottom)grid.current.scrollTop+=tile.top-frame.top
  },[current.line,active?.id,column?.key])
  const included=new Map(rows.map(r=>[r.line,r]))
  const items=column?.values.filter(v=>v.lines.some(line=>included.has(line)))||[]
  return <div className="ws-gallery" ref={grid}>
    {items.map(item=>{
      const matched=[...new Set(item.lines.filter(line=>included.has(line)))]
      const all=new Set(item.lines)
      const locks=[...all].filter(line=>locked.has(line)).length
      const show=line=>choose(included.get(line),column.key,item)
      return <section key={item.id} className={item.id===active?.id?'selected':''}>
        <button className="ws-tile" onClick={()=>show(matched.includes(current.line)?current.line:matched[0])}>
          <Value item={item}/><strong>本批 {all.size} 条 · 出现 {item.lines.length} 次</strong>
          {locks>0&&<small>含锁定 {locks} 条</small>}
          {matched.length!==all.size&&<small>筛选内 {matched.length} 条</small>}
          {!!item.pending.length&&<small className="v2-warn">{item.pending.length} 条待核对</small>}
        </button>
        <div className="ws-buttons ws-origins">{matched.map(line=><button key={line} className="ws-pill"
          aria-pressed={current.line===line&&item.id===active?.id} title={'原表第 '+line+' 行'+(locked.has(line)?' · 已锁定':'')}
          onClick={()=>show(line)}>{byLine.get(line).id}{locked.has(line)&&<LockKeyhole size={12} aria-label="已锁定"/>}</button>)}</div>
      </section>
    })}
    {!items.length&&<div className="ws-empty">该变量没有符合条件的取值。</div>}
  </div>
}

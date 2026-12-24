import React,{useRef,useState} from 'react'
import {Mol} from '../../../components/WorkbenchUi'

function point(event){
  return new DOMPoint(event.clientX,event.clientY).matrixTransform(event.currentTarget.getScreenCTM().inverse())
}
function box(a,b){
  return {x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),width:Math.abs(a.x-b.x),height:Math.abs(a.y-b.y)}
}

export function useBoxSelection(enabled,atoms,onSelect){
  const origin=useRef(null)
  const dragged=useRef(false)
  const [rectangle,setRectangle]=useState(null)
  function cancel(){origin.current=null;setRectangle(null)}
  const events=enabled?{
    style:{touchAction:'none'},
    onPointerDown(e){
      if(e.button!==0||!e.isPrimary)return
      origin.current=point(e)
      dragged.current=false
    },
    onPointerMove(e){
      if(!origin.current||!e.buttons||!e.isPrimary)return
      const area=box(origin.current,point(e))
      if(!dragged.current&&Math.max(area.width,area.height)<7)return
      dragged.current=true
      e.currentTarget.setPointerCapture(e.pointerId)
      setRectangle(area)
    },
    onPointerUp(e){
      if(origin.current&&dragged.current&&e.isPrimary){
        const {x,y,width,height}=box(origin.current,point(e))
        const indices=atoms.filter(a=>a.x>=x&&a.x<=x+width&&a.y>=y&&a.y<=y+height).map(a=>a.i)
        if(indices.length)onSelect(indices)
      }
      cancel()
    },
    onPointerCancel:cancel,onLostPointerCapture:cancel,
  }:{}
  return {events,rectangle,dragged}
}

const same=(a,b)=>a.length===b.length&&a.every(i=>b.includes(i))
export function BoundaryGuide({boundary,comparison}){
  const {selected,update,lock,waiting}=comparison
  const options=boundary.options.filter(o=>!same(o.selected,selected)&&lock.every(i=>o.selected.includes(i)))
  return <div className="rv-guidance">
    <b>共同结构只表示对应位置</b>
    {boundary.issues.map(issue=><p className="v2-warn" key={issue}>{issue}</p>)}
    {!options.length?<p>没有可直接替换的边界。请保留整环和锁定原子，或重新点选单键。</p>:
      options.map(option=><details key={option.name}>
        <summary>{option.name} · 保留 {option.selected.length} 个原子</summary>
        <Mol compact smiles={option.core} alt={'边界预览 · '+option.name}/>
        <p>切口 {option.cuts.map(([a,b])=>(a+1)+'—'+(b+1)).join('、')}</p>
        {!!option.added.length&&<p>补入位置 {option.added.map(i=>i+1).join('、')}</p>}
        {!!option.removed.length&&<p>移出位置 {option.removed.map(i=>i+1).join('、')}</p>}
        <button className="rv-pill" disabled={!!waiting}
          onClick={()=>update({selected:option.selected,beforeRepair:selected})}>选用此边界</button>
      </details>)}
  </div>
}

export function SelectionHints({comparison,reference}){
  const {view,selected,lock,prefs,update,run,result}=comparison
  const common=same(view.common,selected)
  const unknown=selected.filter(i=>!view.common.includes(i))
  const invalid=reference.bonds.filter(b=>(b.ring||!b.single)&&selected.includes(b.a)!==selected.includes(b.b))
  const conflict=lock.some(i=>!selected.includes(i))
  return <>
    {prefs.beforeRepair&&<button className="text-button" disabled={!!comparison.waiting}
      onClick={()=>update({selected:prefs.beforeRepair,beforeRepair:null})}>撤销边界调整</button>}
    {!selected.length&&view.boundary?.issues.length>0&&view.views.length>1&&<small className="v2-warn">
      共同结构不能直接保留为母核。点「共同结构」查看边界建议。</small>}
    {unknown.length>0&&view.views.length>1&&<small className="v2-warn">位置 {unknown.map(i=>i+1).join('、')} 未在全部代表图中对齐，请核对后再试算。</small>}
    {selected.length>0&&!result&&(common&&view.boundary?.issues.length?
      <BoundaryGuide boundary={view.boundary} comparison={comparison}/>:
      invalid.length||conflict?<div className="rv-guidance">
        <p>作为母核时，{invalid.length?'红线穿过环或非单键。':''}{conflict?'选区未包含全部锁定原子。':''}</p>
        <button className="text-button" onClick={()=>run('keep')}>预览合法边界</button>
      </div>:<small>可点击「按此母核试拆」核对当前切口，或生成变量建议。</small>)}
  </>
}

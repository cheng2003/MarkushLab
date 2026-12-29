import React,{createContext,useContext,useEffect,useRef,useState} from 'react'
import {Minus,Plus,RotateCcw} from 'lucide-react'
import {api} from '../../../services/api'

export const palette=['#008577','#6354b7','#b46613','#2578b1','#b43868','#68751b']
export const MapCache = createContext(/** @type {Map<string, any> | null} */ (null))
export const bondNames={SINGLE:'单键',DOUBLE:'双键',TRIPLE:'三键',AROMATIC:'芳香键'}

// Both the saved-draft dialog and the first preview draw in RDKit's 840 × 340 frame.
export function Highlight({catalog,parts}){
  if(!parts?.length)return null
  return <svg viewBox="0 0 840 340" aria-hidden="true" className="ws-overlay">
    {parts.map((part,i)=>{
      const color=part.color||palette[i%palette.length]
      const atoms=new Set(part.atoms.filter(a=>catalog.points[a]))
      return <g key={i} stroke={color} fill={color} data-site={part.site}>
        {catalog.lines.map(([a,b],j)=>atoms.has(a)&&atoms.has(b)&&
          <line key={j} x1={catalog.points[a][0]} y1={catalog.points[a][1]} x2={catalog.points[b][0]} y2={catalog.points[b][1]}
            strokeWidth="26" strokeLinecap="round"/>)}
        {[...atoms].map(a=><circle key={a} data-atom={a} cx={catalog.points[a][0]} cy={catalog.points[a][1]} r="19"/>)}
      </g>
    })}
  </svg>
}

function Ownership({catalog,parts,labels}){
  // Place callouts in the margins, avoiding intersections with the molecule,
  // including dense ring systems. A leader ends at an actual owned atom.
  const entries=(parts||[]).flatMap((part,i)=>{
    const points=part.atoms.map(a=>catalog.points[a])
    if(!points.length)return []
    const mean=points.reduce((n,p)=>n+p[1],0)/points.length
    const side=mean<170?0:1
    const [x,y]=points.sort((a,b)=>side?b[1]-a[1]:a[1]-b[1])[0]
    return [{x,y,side,label:labels[i],color:palette[i%palette.length]}]
  })
  return <g className="fc-callouts">{[0,1].map(side=>{
    const lane=entries.filter(e=>e.side===side).sort((a,b)=>a.x-b.x)
    const width=(side?820:680)/Math.max(1,lane.length)
    let edge=0
    return lane.map(({x,y,label,color},i)=>{
      const step=Math.min(width,Math.max(84,label.length*18+20))
      const cx=Math.max(edge+step/2,Math.min(x,(side?830:690)-(lane.length-i-.5)*step))
      const cy=side?313:26
      edge=cx+step/2
      return <g key={i}>
        <line x1={x} y1={y} x2={cx} y2={cy} stroke={color} strokeDasharray="5 4" strokeWidth="2"/>
        <text x={cx} y={cy+9} textAnchor="middle" fill={color} stroke="white" strokeWidth="6" paintOrder="stroke"
          fontSize={Math.min(26,step*1.4/label.length)} fontWeight="700">{label}</text>
      </g>
    })
  })}</g>
}

export function BondLayer({catalog,parts,choices,chosen,disabled,select,preview=false,labels,pins}){
  return <>
    <Highlight catalog={catalog} parts={parts}/>
    {preview&&<svg viewBox="0 0 840 340" className="fc-lines" aria-hidden="true">
      <Ownership {...{catalog,parts,labels}}/>
      {choices.map(item=>{
        const [a,b]=catalog.lines[item.bond].map(k=>catalog.points[k])
        const x=(a[0]+b[0])/2,y=(a[1]+b[1])/2
        const dx=b[0]-a[0],dy=b[1]-a[1],length=Math.hypot(dx,dy)||1
        return <g key={item.bond}>
          {chosen.includes(item)&&<path d={['M',x+dy*38/length,y-dx*38/length,'L',x-dy*38/length,y+dx*38/length].join(' ')}
            stroke="#c25108" strokeWidth="5" strokeDasharray={pins?.includes(item.bond)?undefined:'8 5'}/>}
          <line x1={x-.32*dx} y1={y-.32*dy} x2={x+.32*dx} y2={y+.32*dy}
            onClick={()=>{if(!disabled(item))select(item)}} className="fc-hit" data-hit={item.bond+1}/>
        </g>
      })}
    </svg>}
    {choices.map((item,i)=>{
      const [a,b]=catalog.lines[item.bond]
      const start=catalog.points[a],end=catalog.points[b]
      // Keep canonical bond numbers even when a saved view hides other choices.
      const number=preview?item.bond+1:i+1
      const label=preview?'键 '+number+' · 原子 '+(a+1)+'–'+(b+1)+' · '+bondNames[catalog.orders[item.bond]]:'选择切分位置 '+(i+1)
      return <button key={item.bond} type="button" className="fc-bond" disabled={disabled(item)}
        data-bond={item.bond} data-atoms={[a,b].join(',')} aria-pressed={chosen.includes(item)}
        data-pinned={pins?.includes(item.bond)} aria-label={label}
        aria-description={pins?(pins.includes(item.bond)?'已指定，再点取消':chosen.includes(item)?'当前方案的其他切口，点击指定':'点击指定'):undefined}
        title={label} onClick={()=>select(item)}
        style={{left:(item.x??50*(start[0]+end[0])/840)+'%',top:(item.y??50*(start[1]+end[1])/340)+'%'}}>{number}</button>
    })}
  </>
}

// This cache belongs to a single matching result. A retry replaces just the failed map.
// A late response for a different fragment cannot paint over the current picture.
function useMap(value,mode,xSites){
  const cache=useContext(MapCache)
  const key=JSON.stringify([mode,value,xSites])
  const [result,setResult]=useState(null)
  const entry=React.useMemo(()=>{
    if(cache.has(key))return cache.get(key)
    const resource={listeners:new Set(),state:null}
    resource.load=()=>{
      if(resource.pending)return
      const publish=state=>{
        resource.state=state
        for(const fn of resource.listeners)fn(state)
      }
      publish(null)
      resource.pending=api('/structure/cut-map',{method:'POST',body:{smiles:value,mode,x_sites:xSites}})
        .then(map=>publish({key,map})).catch(()=>publish({key,error:true}))
        .finally(()=>{resource.pending=null})
    }
    cache.set(key,resource)
    return resource
  },[cache,key,value,mode,xSites])
  useEffect(()=>{
    entry.listeners.add(setResult)
    if(entry.state)setResult(entry.state)
    else entry.load()
    return ()=>entry.listeners.delete(setResult)
  },[entry])
  return [result?.key===key?result:null,entry.load]
}

export function Diagram({value,mode='fragment',xSites=0,alt,zoom=false,children,onStatus,onInspect,onMap}){
  const [result,retry]=useMap(value,mode,xSites)
  const [broken,setBroken]=useState(null)
  const [view,setView]=useState({scale:1,x:0,y:0})
  const drag=useRef(null)
  const failed=result&&(result.error||broken===result||!result.map?.image)
  const notify=useRef(onStatus)
  notify.current=onStatus
  useEffect(()=>{
    if(onMap)onMap(failed?null:result?.map||null)
  },[result,failed,onMap])
  useEffect(()=>{
    if(failed)notify.current?.('failed')
  },[failed])
  function move(x,y,scale=view.scale){
    const clamp=(n,max)=>Math.min(max,Math.max(-max,n))
    setView({scale,x:clamp(x,42*(scale-1)),y:clamp(y,48*(scale-1))})
  }
  function pan(e){
    if(view.scale===1||e.target.closest('button,.fc-hit')||e.button!==0)return
    const {width,height}=e.currentTarget.getBoundingClientRect()
    drag.current={x:e.clientX,y:e.clientY,width,height,view}
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  return <div className={'fc-diagram'+(zoom?' fc-zoom':'')} data-zoom={view.scale}>
    {failed?<div className="fc-failure" role="alert">
      <span>绘图失败，待核对</span>
      <button type="button" className="text-button" onClick={()=>{notify.current?.('loading');retry()}}>重试绘图</button>
      {onInspect&&<button type="button" className="text-button" onClick={onInspect}>查看原分子</button>}
    </div>:!result?<small role="status">正在绘图…</small>:<>
      <div className="fc-stage" data-pan={view.scale>1} onPointerDown={pan}
        onLostPointerCapture={()=>{drag.current=null}} onPointerMove={e=>{
          const start=drag.current
          if(start)move(start.view.x+100*(e.clientX-start.x)/start.width,start.view.y+100*(e.clientY-start.y)/start.height)
        }}>
        <div className="fc-frame" style={{transform:'translate('+view.x+'%,'+view.y+'%) scale('+view.scale+')'}}>
          <img draggable="false" alt={alt} onError={()=>setBroken(result)} onLoad={()=>notify.current?.('ready')}
            src={'data:image/svg+xml;base64,'+result.map.image}/>
          {children?.(result.map)}
        </div>
      </div>
      {zoom&&<div className="fc-tools">
        <button type="button" disabled={view.scale>=4} aria-label={'放大'+alt} title="放大后拖动画面" onClick={()=>move(view.x,view.y,view.scale+.5)}><Plus size={15}/></button>
        <button type="button" disabled={view.scale<=1} aria-label={'缩小'+alt} onClick={()=>move(view.x,view.y,view.scale-.5)}><Minus size={15}/></button>
        <button type="button" aria-label={'复位'+alt} onClick={()=>move(0,0,1)}><RotateCcw size={14}/></button>
      </div>}
    </>}
  </div>
}

export function FormulaMap({formula,active,onSelect,onExpand,expanded}){
  return <div className="fc-formula">
    <Diagram value={formula.core} mode="formula" xSites={formula.x_sites||0} alt="预览通式">
      {map=><>
        <Highlight catalog={map} parts={[{atoms:active.map(s=>map.sites[s])}]}/>
        {Object.entries(map.sites).map(([site,i])=><button type="button" key={site} className="fc-site"
          aria-label={'定位 '+(formula.site_labels?.[site]||site)} aria-pressed={active.includes(site)}
          title={'查看 '+(formula.site_labels?.[site]||site)+' 的完整片段'}
          style={{left:map.points[i][0]/8.4+'%',top:map.points[i][1]/3.4+'%'}} onClick={()=>onSelect(site)}/>)}
      </>}
    </Diagram>
    <button type="button" className="text-button" onClick={onExpand}>{expanded?'收起通式大图':'放大预览通式'}</button>
  </div>
}

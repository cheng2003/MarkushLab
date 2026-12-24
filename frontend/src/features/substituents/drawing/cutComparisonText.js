// All atom numbers below refer to the indexed fragment drawing, never to source rows.
// Use structural facts only. Do not infer an assignment from text or segment length.
const elements={O:'氧',N:'氮',S:'硫',F:'氟',Cl:'氯',Br:'溴',I:'碘',P:'磷',C:'碳'}
const orders={SINGLE:'–',DOUBLE:'=',TRIPLE:'≡',AROMATIC:':'}
const labelOf=(item,part)=>item.labels[item.sites.indexOf(part.site)]||part.site
const owner=(cut,index)=>cut.segments.find(part=>part.atoms.includes(index))

export function togglePin(cuts,pins,bond){
  const next=pins.includes(bond)?pins.filter(b=>b!==bond):[...pins,bond]
  return cuts.some(c=>next.every(b=>c.bonds.some(pair=>pair.bond===b)))?next:null
}

export function cutEndpoints(cut,map){
  if(!map?.elements)return ''
  const atom=index=>(map.elements[index]==='*'?'*A'+map.ports[index]:map.elements[index])+'('+(index+1)+')'
  return cut.bonds.map(({bond})=>{
    const [a,b]=map.lines[bond]
    return atom(a)+(orders[map.orders[bond]]||'·')+atom(b)
  }).join('、')
}

function nitrogenRelation(item,cut,index,map){
  // Only describe an unambiguous one-carbon terminal group connected to N or C–N.
  const neighbors=a=>map.lines.flatMap(([x,y],i)=>map.orders[i]!=='SINGLE'?[]:x===a?[y]:y===a?[x]:[])
  const last=cut.segments.at(-1)
  if(last.atoms.length!==1||map.elements[last.atoms[0]]!=='C')return ''
  const adj=neighbors(last.atoms[0])
  if(adj.length!==1||map.lines.filter(edge=>edge.includes(last.atoms[0])).length!==1)return ''
  const label=labelOf(item,last)
  if(adj[0]===index)return label+' 直连氮'
  if(map.elements[adj[0]]==='C'&&neighbors(adj[0]).includes(index))return label+' 经碳接氮'
  return ''
}

export function explainCut(item,cut,map){
  if(!map?.elements||!cut?.segments.length)return ''
  const symbol=map.elements
  const named=index=>elements[symbol[index]]||symbol[index]
  const assigned=index=>owner(cut,index)
  const indices=symbol.map((_,i)=>i).filter(i=>assigned(i))
  const hetero=indices.filter(i=>!['C','H','*'].includes(symbol[i]))
  const nitrogen=hetero.filter(i=>symbol[i]==='N')
  const carbonyl=map.lines.filter(([a,b],i)=>map.orders[i]==='DOUBLE'&&
    [symbol[a],symbol[b]].sort().join('')==='CO'&&assigned(a)&&assigned(a)===assigned(b))
  if(carbonyl.length===1&&nitrogen.length<=1){
    const co=labelOf(item,assigned(carbonyl[0][0]))
    const n=nitrogen.length?labelOf(item,assigned(nitrogen[0])):''
    return n===co?'羰基和氮归 '+co:'羰基归 '+co+(n?'，氮归 '+n:'')
  }
  if(hetero.length===1){
    const index=hetero[0],part=assigned(index),label=labelOf(item,part)
    const name=named(index)
    if(nitrogen.length&&item.topology!=='joint'&&map.lines.filter(line=>line.includes(index)).length>=3){
      const relation=nitrogenRelation(item,cut,index,map)
      if(relation)return '氮归 '+label+'，'+relation
    }
    if(part.atoms.length===1)return name+'单独归 '+label
    if(part.atoms.length===2&&part.atoms.some(i=>symbol[i]==='C'))return name+'和一个碳归 '+label
    return name+'归 '+label+'（共 '+part.atoms.length+' 个原子）'
  }
  const empty=cut.segments.find(part=>!part.atoms.length)
  if(empty){
    const kind={hydrogen:'氢',single_bond:'单键直连',double_bond:'双键直连',triple_bond:'三键直连'}[empty.kind]
    if(kind)return labelOf(item,empty)+' 为'+kind
  }
  const pair=cut.segments.filter(s=>s.atoms.length===2)
  if(pair.length===1){
    const [a,b]=pair[0].atoms
    const title=named(a)===named(b)?'两个'+named(a):named(a)+'和'+named(b)
    return title+'归 '+labelOf(item,pair[0])
  }
  const moved=indices.find(index=>item.cuts.some(c=>owner(c,index)?.site!==assigned(index).site))
  return moved===undefined?'':named(moved)+'原子 '+(moved+1)+' 归 '+labelOf(item,assigned(moved))
}

// If several plans still read alike, identify a site whose actual partition differs.
// This is a display hint. The selected key remains the complete server-issued cut ID.
export function comparisonLabels(item,map){
  const result=new Map(),ties=new Map()
  if(!map?.elements)return result
  for(const cut of item.cuts){
    const text=explainCut(item,cut,map)
    if(!ties.has(text))ties.set(text,[])
    ties.get(text).push(cut)
    result.set(cut.id,text)
  }
  for(const [title,cuts] of ties){
    if(cuts.length<2)continue
    for(const c of cuts){
      const pair=c.segments.find(p=>p.atoms.length===2&&p.atoms.every(a=>map.elements[a]==='C')&&
        cuts.every(other=>other===c||other.segments.find(x=>x.site===p.site)?.atoms.length!==2))
      if(pair){
        result.set(c.id,title+' · '+labelOf(item,pair)+' 含两碳')
        continue
      }
      const changed=c.segments.find(p=>p.atoms.length&&cuts.every(other=>other===c||
        other.segments.find(x=>x.site===p.site)?.atoms.length!==p.atoms.length))
      if(changed)result.set(c.id,title+' · '+labelOf(item,changed)+' 含 '+changed.atoms.length+' 个原子')
    }
  }
  return result
}

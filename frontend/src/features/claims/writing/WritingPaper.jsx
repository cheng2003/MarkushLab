import { ValueFigure } from '../../substituents/ValueFigure'
import FragmentEvidence from '../../substituents/review/FragmentEvidence'
import React,{useState} from 'react'
import { ArrowRight, PenLine } from 'lucide-react'
import { Mol } from '../../../components/WorkbenchUi'
import { VariableMap } from '../../substituents/review/VariableMap'
import { labels, scoped } from './writingOptions'
import { VariableName, Navigator, Assist } from './WritingControls'

const escape=text=>text.replace(/[.*+?^$\x7b\x7d()|[\]\\]/g,'\\$&')

function RichText({block,desk}){
  const {view,locate}=desk
  const columns=view.variables.filter(c=>block.columns.includes(c.key))
  const tokens=columns.map(c=>escape(c.label)).sort((a,b)=>b.length-a.length)
  const re=new RegExp('(片段 A[0-9]+'+(tokens.length?'|(?<![A-Za-z0-9])(?:'+tokens.join('|')+')(?![A-Za-z0-9])':'')+')','g')
  const content=block.manual?block.text:(block.ring_reference||block.text)
  return content.split(re).map((part,i)=>{
    const column=columns.find(c=>c.label===part)
    const figure=view.engine.fragments.find(f=>f.label===part)
    if(column)return <button key={i} className="wd-var" onClick={()=>locate(column,block.key)}
      aria-label={'查看 '+column.label+' 实际取值'}><VariableName value={column.label}/></button>
    if(figure)return <button key={i} className="wd-inline" title={part+' · '+(figure.input_ids||[]).join('、')}
      onClick={()=>{
        const match=columns.find(c=>c.values.some(v=>v.value===figure.smiles))||columns[0]
        if(match)locate(match,block.key)
      }}><Mol smiles={figure.smiles} compact substituent monochrome alt={part}/></button>
    return <React.Fragment key={i}>{part.split(/(C\d+(?:-C?\d+)?)/g).map((s,n)=>
      n%2?s.split(/(\d+)/).map((p,k)=>k%2?<sub key={k}>{p}</sub>:p):s)}</React.Fragment>
  })
}

function Nested({entry}){
  return <div className="wd-nested">
    <Mol smiles={entry.figure} substituent alt="下一级母体"/>
    {entry.variables.map((v,n)=>{
      const values=[...new Set(entry.options.map(item=>(item.values||[item.value])[n]))]
      return <div key={v}><b>{v}</b>
        {values.map((value,i)=>value?<Mol key={i} compact smiles={value} substituent alt={v+' 的取值'}/>:<span key={i}>H</span>)}
      </div>
    })}
  </div>
}

function Paragraph({desk,block}){
  const column=desk.view.variables.find(c=>c.key===block.columns[0])
  return <div className={'wd-paragraph'+(block.conflict?' conflict':'')+(desk.anchor===block.key?' wd-anchor':'')} data-block={block.key}>
    <div className="wd-para-tools">
      {(block.manual||block.conflict)&&<small>{block.conflict?'结构已变 · 需选择':'人工修改'}</small>}
      {(desk.canEdit(block)||block.conflict)&&<button className="wd-edit" disabled={desk.view.reviewed}
        aria-label={block.section==='maximum'&&!block.conflict?'编辑上位定义':(block.conflict?'比较冲突':'编辑')+' · '+labels[block.section]} onClick={()=>desk.edit(block)}>
        <PenLine size={13}/>{block.conflict?'比较冲突':block.section==='maximum'?'编辑上位定义':'编辑'}</button>}
    </div>
    <p><RichText {...{block,desk}}/></p>
    {block.nested!=null&&column&&<Nested entry={column.nested[block.nested]}/>}
  </div>
}

export function Values({desk,column}){
  const {workspace,view}=desk
  const [query,setQuery]=useState('')
  const [filter,setFilter]=useState('')
  const pending=filter==='pending'
  // Only map an unclassified structure to a value if its sources identify
  // one unique entry. Keep the original report when mapping is uncertain.
  const uncovered=column.uncovered_items||[]
  const missing=new Set()
  for(const item of uncovered){
    const candidates=column.values.filter(v=>item.ids.length&&item.ids.every(id=>v.ids.includes(id)))
    const exact=candidates.filter(v=>v.value===item.smiles)
    const value=exact.length===1?exact[0]:candidates.length===1?candidates[0]:null
    if(value)missing.add(value)
  }
  const canFilter=missing.size>0&&missing.size===column.uncovered&&uncovered.length===missing.size
  const unclassified=filter==='unclassified'&&canFilter
  const id=query.trim()
  const issues=column.values.filter(item=>item.pending.length)
  const values=column.values.map((item,index)=>({item,index})).filter(({item})=>
    (!pending||item.pending.length)&&(!unclassified||missing.has(item))&&(!id||item.ids.includes(id)))
  const first=values[0]?.item
  const line=first?.lines[id?first.ids.indexOf(id):0]??workspace.cursor.line
  const definitions=view.blocks.filter(b=>b.section==='definition'&&b.columns.includes(column.key))
  return <>
    <div className="v2-row"><h3>{column.label} · {column.values.length} 种完整取值</h3>
      {column.slot.startsWith('R')&&!view.reviewed&&<button className="text-button" onClick={()=>desk.rename(column)}>变量改名</button>}</div>
    {!view.reviewed&&definitions.map((b,i)=><button key={b.key} className="button secondary small"
      onClick={()=>desk.edit(b)}>编辑取值文字{definitions.length>1?' · '+(i+1):''}</button>)}
    <button className="button secondary" disabled={!first&&(!workspace.cursor.line||!!id||pending||unclassified)}
      onClick={()=>desk.trace(column,line)}>回到取代基核对 <ArrowRight size={15}/></button>
    {(column.values.length>8||column.values.some(v=>v.ids.length>8)||issues.length>0||canFilter)&&<div className="input-find">
      <input type="search" aria-label="按来源编号查取值" placeholder="精确查来源编号" value={query} onChange={e=>setQuery(e.target.value)}/>
      {canFilter&&<button className="ws-pill" aria-pressed={unclassified}
        onClick={()=>setFilter(unclassified?'':'unclassified')}>未归类 {missing.size} 种</button>}
      {!!issues.length&&<button className="ws-pill" aria-pressed={pending}
        onClick={()=>setFilter(pending?'':'pending')}>待核对 {issues.length} 种</button>}
      {(id||pending||unclassified)&&<span>显示 {values.length} 种</span>}
    </div>}
    {!values.length&&column.values.length>0&&<small>没有符合条件的取值。</small>}
    <div className="wd-values">
      {values.map(({item,index})=><div key={item.id}>
        <button className="wd-value" onClick={()=>desk.trace(column,item.lines[id?item.ids.indexOf(id):0])} title="返回取代基核对并调整结构">
          {item.text&&<b>{item.text}</b>}
          {(!item.text||['hydrogen','repeat_zero','single_bond','double_bond','triple_bond'].includes(item.kind))&&<Mol compact smiles={item.ring?.figure||item.value} substituent alt={'实际取值 '+(index+1)}/>}
          <small>{item.display&&!item.text?item.display+' · ':''}{item.lines.length} 条来源{item.pending.length?' · 待核对':''}</small>
        </button>
        {item.ring?<small>{item.ring.label} · {item.ring_note}</small>:item.direction&&<small>{item.direction}</small>}
        <div className="wd-source">
          {item.lines.map((line,n)=>(!id||item.ids[n]===id)&&<button key={line+':'+n} className="text-button"
            onClick={()=>desk.trace(column,line)} title={'查看原始行 '+line}>{item.ids[n]}</button>)}
        </div>
      </div>)}
    </div>
  </>
}

function Unclassified({column,desk}){
  const [open,setOpen]=useState(false)
  const items=column.uncovered_items
  if(!items?.length||items.length!==column.uncovered)return <p className="wd-alert">尚有 {column.uncovered} 种取值未归入规则类别，请核对具体结构。</p>
  return <details className="wd-alert wd-unclassified" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>未归类 {items.length} 种 · 查看结构与来源</summary>
    {open&&<div className="wd-unclassified-grid">{items.map((item,i)=><div key={i}>
      <Mol compact substituent monochrome smiles={item.smiles} alt={'未归类取值 '+(i+1)}/>
      <div className="wd-source">{item.ids.map(id=>{
        const value=column.values.find(v=>v.ids.includes(id))
        const line=value?.lines[value.ids.indexOf(id)]
        return line?<button key={id} className="text-button" onClick={()=>desk.trace(column,line)}>{id}</button>:<span key={id}>{id}</span>
      })}</div>
    </div>)}</div>}
  </details>
}

export function ScopeDesk({desk}){
  const {active,view}=desk
  const blocks=view.blocks.filter(b=>b.columns.includes(active?.key)&&b.section!=='definition')
  return <div className="wd-layout wd-scope">
    <Navigator desk={desk}/>
    <section className="v2-panel wd-middle">
      {active?<><div className="v2-row"><h2>{active.label} 的范围定义</h2><span className="wd-badge">建议范围</span></div>
        <div className="wd-tags">{active.categories.map((c,i)=><span key={i}>{c.name} · {c.count}</span>)}</div>
        {active.uncovered>0&&<Unclassified key={active.key} column={active} desk={desk}/>}
        {blocks.map(b=><section key={b.key} className="wd-level"><h3>{labels[b.section]}</h3><Paragraph desk={desk} block={b}/>
          {b.joint&&<details><summary>共同成环的原始编号 · {b.joint.length} 条</summary>
            <p>同时选中对应变量可导出联合定义。原编号 {view.rows.filter(r=>b.joint.includes(r.line)).map(r=>r.id).join('、')}</p></details>}
          {b.multiplicity&&<details><summary>查看各编号的取代数与适用位置</summary><p>仅在共同选择这些位点时导出。m 只记录实际取代数，仍需核对位置组合。</p>
            {view.rows.filter(r=>b.multiplicity[r.line]!=null).map(r=><span key={r.line}>{r.id} · m = {b.multiplicity[r.line]}　</span>)}</details>}
        </section>)}
        {!blocks.length&&<p>未找到安全的自动概括方式，请先保留实际取值。</p>}
        {!!active.additions.length&&<Assist desk={desk} key={active.key} column={active}/>}
      </>:<p>固定结构没有需要分层的变量。可直接进入正文。</p>}
    </section>
    <aside className="v2-panel wd-side">{active&&<><span className="wd-badge actual">实际提取</span>
      <Values key={active.key} desk={desk} column={active}/></>}</aside>
  </div>
}

function ActualParagraph({column,index=false,reference=false}){
  const sameDirection=column.values.every(v=>v.direction===column.values[0]?.direction)
  return <p className="wd-literal"><VariableName value={column.label}/>{index?'  ':'选自'}{column.values.map((v,i)=><React.Fragment key={v.id}>
    {index?'（'+(i+1)+'）':i?'、':''}
          {v.display}
          {reference && !v.display
            ? '见上文第 ' + (i + 1) + ' 项'
            : !reference &&
              !['absent', 'atom', 'unresolved'].includes(v.kind) &&
              !(v.kind === 'fragment' && v.text && !v.ring) && (
                <span className="wd-inline">
                  <ValueFigure item={v} alt={'具体取代基 ' + (i + 1)} />
                </span>
              )}
    {v.direction&&(!sameDirection||i===column.values.length-1)&&(v.direction.startsWith('（')?v.direction:'（'+v.direction+'）')}
  </React.Fragment>)}。</p>
}

export function Paper({desk}){
  const {view,sections,selected}=desk
  const keys=new Set(selected.map(c=>c.key))
  const shown=view.actual_columns?.filter(c=>c.members.some(k=>keys.has(k)))||selected
  const actual=new Map(shown.map(c=>[c.key,c]))
  const engine=view.engine
  const textByKey=new Map(view.blocks.map(b=>[b.key,b]))
  const has=key=>sections.includes(key)
  const graphics=has('definition')?(view.definition_graphics||[]).filter(g=>!(has('actual')||has('audit'))||!actual.has(g.key)):[]
  const fragments=(view.fragment_sets||[]).filter(f=>has('definition')||f.keys.some(k=>keys.has(k)))
  const cap=column=>engine.structures[column.group].label+' · '+column.label
  const drawn=new Set()
  const paragraphs=view.blocks.filter(b=>scoped.has(b.section)&&has(b.section)&&b.columns.every(key=>selected.some(c=>c.key===key)))
  return <div className="wd-sheet" ref={desk.paper}>
    <article className="wd-paper">
      <div className="wd-running">{desk.hasEdits?'编辑稿 · ':''}待核对稿</div>
      {(has('definition')||has('figures'))&&<h2>{has('definition')?'通式及定义':'通式与结构'}</h2>}
      {view.manifest.map((entry,i)=>{
        if(entry.kind==='paragraph')return has('definition')?<Paragraph key={i} desk={desk} block={textByKey.get(entry.key)}/>:null
        if(!has('figures'))return null
        const figure=engine.body[entry.index]
        return (figure.figures||[figure]).map(item=>{
          if(drawn.has(item.group))return null
          drawn.add(item.group)
          const label=engine.structures[item.group].label
          return <figure className="wd-figure" key={item.group}>
            <VariableMap workspace={desk.workspace} group={{name:item.group,core:item.smiles,x_sites:item.x_sites}}
              monochrome onChoose={key=>{
                const column=view.variables.find(c=>c.key===key)
                if(column)desk.locate(column)
              }}/>
            <figcaption>{label}</figcaption>
          </figure>
        })
      })}
      {has('maximum')&&<h2>拟议上位范围</h2>}
      {paragraphs.filter(b=>b.section==='maximum').map(b=><React.Fragment key={b.key}>
        <h4>{cap(selected.find(c=>b.columns.includes(c.key)))}</h4><Paragraph block={b} desk={desk}/></React.Fragment>)}
      {(has('preferred')||has('layers')||has('actual'))&&<h2>{has('preferred')||has('layers')?'优选实施方案':'具体取代基'}</h2>}
      {[...selected,...shown.filter(c=>!keys.has(c.key))].map(c=>{
        const items=paragraphs.filter(b=>b.columns[0]===c.key&&b.section!=='maximum')
        if(!items.length&&!(has('actual')&&actual.has(c.key)))return null
        return <React.Fragment key={c.key}><h4 data-block={'actual:'+c.key}>{cap(c)}</h4>
          {items.map(b=><Paragraph key={b.key} block={b} desk={desk}/>)}
          {has('actual')&&actual.has(c.key)&&<ActualParagraph column={actual.get(c.key)}/>}</React.Fragment>
      })}
      {!!graphics.length&&<section className="wd-graphics">
        <h2>正文取值图示与来源</h2>
        {graphics.map(g=><div key={g.key+'#'+g.id}>
          <b>{g.group} · {g.label}{g.name&&' · '+g.name} · {g.ids.length} 次 · 编号 {g.ids.join('、')}</b>
          <Mol compact substituent monochrome smiles={g.structure} alt={g.label+'结构图'}/>
          <small>{g.direction}</small>
        </div>)}
      </section>}
      {(has('definition')||has('actual')||has('audit'))&&<FragmentEvidence data={view} paper
        keys={has('definition')?null:[...keys]}/>}
      {has('audit')&&<div className="wd-appendix">
        <h2>附表 · 核对结果及结构来源</h2>
        <small>另页列出全部 {view.rows.length} 条输入，其中 {view.check.pending} 条待核对。</small>
        {shown.some(c=>c.values.length>0)&&<h3>实际取值索引</h3>}
        {shown.filter(c=>c.values.length>0).map(c=><div key={c.key}><h4>{cap(c)}</h4>
          <ActualParagraph column={c} index reference={has('actual')}/></div>)}
        <table><thead><tr><th>行号</th><th>编号</th><th>基础稿</th><th>实际取值序号</th></tr></thead>
          <tbody>{view.rows.map(row=><tr key={row.line}><td>{row.line}</td><td>{row.id}</td>
            <td>{[{undo:'已撤回',excluded:'已排除'}[row.disposition]||{verified:'还原一致',ambiguous:'拆分方式待确认',unconfirmed:'切口待确认',excluded:'已排除或撤回',incomplete:'未核完',unassigned:'未匹配',unverified:'还原待核对',invalid:'输入异常'}[row.status]||'待核对',
              row.wording,...row.reasons.filter(Boolean)].join('，')}</td>
            <td>{[...shown.flatMap(c=>c.values.map((v,i)=>v.lines.includes(row.line)?cap(c)+'（'+(i+1)+'）':null)),
              ...fragments.flatMap(f=>f.plans.map((p,i)=>p.sources.some(s=>s.line===row.line)?f.reference+'（切法 '+(i+1)+'）':null))
            ].filter(Boolean).join('、')||'—'}</td>
          </tr>)}</tbody></table>
      </div>}
      {!sections.length&&<p>请在右侧勾选需要导出的内容。</p>}
    </article>
  </div>
}

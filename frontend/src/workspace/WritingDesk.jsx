import React,{useEffect,useRef,useState} from 'react'
import {ArrowRight, Check, Download, FileText, History, Layers, PenLine, Sparkles} from 'lucide-react'
import {api} from '../api'
import {Busy, Modal, Mol} from '../common'
import RenameVariable from './RenameVariable'
import {VariableMap} from './VariableMap'
import './writing.css'

const labels={figures:'通式结构图',definition:'完整通式定义',actual:'指定变量的实际取值',layers:'取代基分层定义',
  maximum:'上位范围',preferred:'优选实施方案',audit:'核对结果及结构对应表'}
const scoped=new Set(['actual','layers','maximum','preferred'])
const toggle=(list,key)=>list.includes(key)?list.filter(item=>item!==key):[...list,key]
const stored=(key,fallback)=>{try{return JSON.parse(sessionStorage.getItem(key))??fallback}catch{return fallback}}
const remember=(key,value)=>{try{sessionStorage.setItem(key,JSON.stringify(value))}catch{/* current render only */}}
const escape=text=>text.replace(/[.*+?^$\x7b\x7d()|[\]\\]/g,'\\$&')

function VariableName({value}){
  const match=value.match(/^([RX])(\d+[a-z]?)$/)
  return match?<>{match[1]}<sup>{match[2]}</sup></>:value
}

function RichText({block,desk}){
  const {view,locate}=desk
  const columns=view.variables.filter(c=>block.columns.includes(c.key))
  const tokens=columns.map(c=>escape(c.label)).sort((a,b)=>b.length-a.length)
  const re=new RegExp('(片段 A[0-9]+'+(tokens.length?'|(?<![A-Za-z0-9])(?:'+tokens.join('|')+')(?![A-Za-z0-9])':'')+')','g')
  return block.text.split(re).map((part,i)=>{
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

function ChangeText({desk,block,initial,onClose}){
  const temporary=JSON.stringify(['paragraph',desk.workspace.actor,desk.path,block.key,block.basis,desk.view.serial])
  const [draft]=useState(()=>stored(temporary,null))
  const [text,setText]=useState(initial??draft??block.text)
  useEffect(()=>{remember(temporary,text)},[temporary,text])
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  async function save(action) {
    setBusy(true);setError('')
    try {
      await desk.save('/edit',{key:block.key,action,...(action==='write'?{text}:{})})
      try{sessionStorage.removeItem(temporary)}catch{}
      onClose()
    } catch(e){setError(e.message)}
    finally{setBusy(false)}
  }
  return <Modal title={block.conflict?'比较人工文字与新结构':'编辑段落'} pending={busy} onClose={()=>!busy&&onClose()}>
    <div className="wd-form">
      <b>当前系统原文</b><p>{block.system}</p>
      {block.conflict&&<><b>旧版人工文字</b><p className="wd-alert">{block.conflict.text}</p>
        <button className="text-button" onClick={()=>setText(block.conflict.text)}>复制旧文到编辑区</button></>}
      {draft!=null&&draft!==block.text&&initial==null&&<p>已恢复本标签页未提交的文字，仅保存段落后才用于导出。</p>}
      <label>人工正文<textarea aria-label="人工正文" value={text} rows="5" maxLength={20000}
        onChange={e=>setText(e.target.value)} disabled={busy}/></label>
      <small>请保留变量名、实际取值和片段标记。文字编辑不改变结构，语义需人工核对。</small>
      {error&&<p role="alert">{error}</p>}
      <div className="v2-row">
        <button className="button secondary" disabled={busy} onClick={()=>save('reset')}>采用系统原文</button>
        <button className="button primary" disabled={busy||!text.trim()} onClick={()=>save('write')}>保存段落</button>
      </div>
    </div>
  </Modal>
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
      <button className="wd-edit" disabled={desk.view.reviewed}
        aria-label={(block.conflict?'比较冲突':'编辑')+' · '+labels[block.section]} onClick={()=>desk.edit(block)}>
        <PenLine size={13}/>{block.conflict?'比较冲突':'编辑'}</button>
    </div>
    <p><RichText {...{block,desk}}/></p>
    {block.nested!=null&&column&&<Nested entry={column.nested[block.nested]}/>}
  </div>
}

function Values({desk,column}){
  const {workspace,view}=desk
  const definitions=view.blocks.filter(b=>b.section==='definition'&&b.columns.includes(column.key))
  return <>
    <div className="v2-row"><h3>{column.label} · {column.values.length} 种完整取值</h3>
      {column.slot.startsWith('R')&&!view.reviewed&&<button className="text-button" onClick={()=>desk.rename(column)}>修改名称</button>}</div>
    {!view.reviewed&&definitions.map((b,i)=><button key={b.key} className="button secondary small"
      onClick={()=>desk.edit(b)}>修改 {column.label} 定义{definitions.length>1?' · '+(i+1):''}</button>)}
    <div className="wd-values">
      {column.values.map((item,i)=><div key={item.id}>
        <button className="wd-value" onClick={()=>desk.trace(column,item.lines[0])} title="返回取代基核对并调整结构">
          {item.text?<b>{item.text}</b>:<Mol compact smiles={item.value} substituent alt={'实际取值 '+(i+1)}/>}
          <small>{item.display&&!item.text?item.display+' · ':''}{item.lines.length} 条来源{item.pending.length?' · 待核对':''}</small>
        </button>
        {item.direction&&<small>{item.direction}</small>}
        <div className="wd-source">
          {item.lines.map((line,n)=><button key={line+':'+n} className="text-button"
            onClick={()=>desk.trace(column,line)} title={'查看原始行 '+line}>{item.ids[n]}</button>)}
        </div>
      </div>)}
    </div>
    <button className="button secondary" onClick={()=>desk.trace(column,column.values[0]?.lines[0]||workspace.cursor.line)}>
      调整具体结构与切分 <ArrowRight size={15}/></button>
  </>
}

function Navigator({desk}){
  const {view,active,locate}=desk
  return <aside className="v2-panel wd-navigation">
    <h3>通式与变量</h3>
    {Object.entries(view.engine.structures).map(([name,group])=><div key={name}>
      <div className="wd-group">{group.label} · {name}</div>
      {view.variables.filter(c=>c.group===name).map(c=><button className="wd-column" key={c.key}
        aria-pressed={c===active} onClick={()=>locate(c)}>
        <b><VariableName value={c.label}/></b><span>{c.values.length} 种</span>
      </button>)}
    </div>)}
    {!view.variables.length&&<small>本稿只有固定结构。</small>}
    <div className="wd-notes">
      <b>基础稿核对</b>
      <span>结构还原 {view.check.restored} / {view.rows.length}</span>
      <span>正文覆盖 {view.check.covered} / {view.rows.length}</span>
      <span>输入待核对 {view.check.pending} 条</span>
      {!view.check.complete&&<strong className="v2-warn">组合范围尚未核完</strong>}
      {!!(view.check.extra||view.check.examples)&&<strong className="ws-scope-note">
        清单外结构 {(!view.check.complete||view.check.extra==null)?'至少 ':''}{view.check.extra??view.check.examples} 个
      </strong>}
      <b>整稿正文复核</b>
      <span>与核验依据一致 {view.check.final.confirmed} / {view.rows.length}</span>
      {view.check.final.pending>0&&<details>
        <summary>待复核 {view.check.final.pending} 条</summary>
        {view.rows.filter(r=>r.wording!=='定义与核验依据一致').map(r=>
          <p key={r.line}>{r.id||'行 '+r.line} · {r.wording}</p>)}
      </details>}
      {view.check.final.changes.map(c=><button key={c.key} className="text-button" onClick={()=>{
        const b=view.blocks.find(b=>b.key===c.key)
        if(b)desk.edit(b)
      }} disabled={view.reviewed}>{labels[c.section]} · 影响 {c.lines.length} 条</button>)}
      <small>基础稿逐行核对。改过的上位、优选及分层文字需人工复核，单选导出不代表整稿覆盖。</small>
    </div>
  </aside>
}

function Assist({desk,column}){
  const [response,setResponse]=useState(null)
  const [waiting,setWaiting]=useState(false)
  const [error,setError]=useState('')
  const maximum=desk.view.blocks.find(b=>b.section==='maximum'&&b.columns.includes(column.key))
  async function ask(){
    setError('');setWaiting(true)
    try{
      setResponse(await api(desk.path+'/suggest',{method:'POST',body:{variable:column.key,digest:desk.view.digest}}))
    } catch(e){setError(e.message)}
    finally{setWaiting(false)}
  }
  const pool=response?.choices||column.additions
  return <div className="wd-suggest">
    <h3>拟议扩展示例</h3>
    <small>来自规则库，不计入实际取值。可选入草稿后自行修改。</small>
    <div className="wd-tags">{pool.map(name=><span key={name}>{name}</span>)}</div>
    {desk.view.agent&&<>
      <button className="button secondary" disabled={waiting} onClick={ask}><Sparkles size={15}/>
        {waiting?'AI 正在比较…':'请 AI 筛选扩展示例'}</button>
      <small>发送类别名称、出现次数和候选名称，不发送结构图、编号或正文。</small>
    </>}
    {error&&<p role="alert">{error}</p>}
    {response&&<p>AI 建议 · {response.reason}</p>}
    {maximum&&<button className="text-button" disabled={desk.view.reviewed} onClick={()=>
      desk.edit(maximum,maximum.text+'在另一些实施方案中，'+column.label+'可选自'+pool.slice(0,3).join('、')+'。')}>插入上位范围草稿</button>}
  </div>
}

function ScopeDesk({desk}){
  const {active,view}=desk
  const blocks=view.blocks.filter(b=>b.columns.includes(active?.key)&&b.section!=='definition')
  return <div className="wd-layout wd-scope">
    <Navigator desk={desk}/>
    <section className="v2-panel wd-middle">
      {active?<><div className="v2-row"><h2>{active.label} 的分层定义</h2><span className="wd-badge">建议范围</span></div>
        <p>先核对右侧实际取值，再选择上位定义和优选范围。下一级取代基不会改变原通式的连接位置。</p>
        <div className="wd-tags">{active.categories.map((c,i)=><span key={i}>{c.name} · {c.count}</span>)}</div>
        {active.uncovered>0&&<p className="wd-alert">尚有 {active.uncovered} 种取值未归入规则类别，请核对具体结构。</p>}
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
      <Values desk={desk} column={active}/></>}</aside>
  </div>
}

function ActualParagraph({column,index=false}){
  const sameDirection=column.values.every(v=>v.direction===column.values[0]?.direction)
  return <p className="wd-literal"><VariableName value={column.label}/>{index?'  ':'选自'}{column.values.map((v,i)=><React.Fragment key={v.id}>
    {index?'（'+(i+1)+'）':i?(i===column.values.length-1?'或':'、'):''}
    {v.display||<span className="wd-inline"><Mol compact substituent monochrome smiles={v.value} alt={'具体取代基 '+(i+1)}/></span>}
    {v.direction&&(!sameDirection||i===column.values.length-1)&&(v.direction.startsWith('（')?v.direction:'（'+v.direction+'）')}
  </React.Fragment>)}。</p>
}

function Paper({desk}){
  const {view,sections,selected}=desk
  const engine=view.engine
  const textByKey=new Map(view.blocks.map(b=>[b.key,b]))
  const has=key=>sections.includes(key)
  const cap=column=>engine.structures[column.group].label+' · '+column.label
  const drawn=new Set()
  const paragraphs=view.blocks.filter(b=>scoped.has(b.section)&&has(b.section)&&b.columns.every(key=>selected.some(c=>c.key===key)))
  return <div className="wd-sheet" ref={desk.paper}>
    <article className="wd-paper">
      <div className="wd-running">待核对稿</div>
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
      {selected.map(c=>{
        const items=paragraphs.filter(b=>b.columns[0]===c.key&&b.section!=='maximum')
        if(!items.length&&!has('actual'))return null
        return <React.Fragment key={c.key}><h4 data-block={'actual:'+c.key}>{cap(c)}</h4>
          {items.map(b=><Paragraph key={b.key} block={b} desk={desk}/>)}
          {has('actual')&&<ActualParagraph column={c}/>}</React.Fragment>
      })}
      {has('audit')&&<div className="wd-appendix">
        <h2>附表 · 核对结果及结构来源</h2>
        <small>另页列出全部 {view.rows.length} 条输入，其中 {view.check.pending} 条待核对。</small>
        {selected.some(c=>c.values.length>0)&&<h3>实际取值索引</h3>}
        {selected.filter(c=>c.values.length>0).map(c=><div key={c.key}><h4>{cap(c)}</h4>
          <ActualParagraph column={c} index/></div>)}
        <table><thead><tr><th>行号</th><th>编号</th><th>基础稿</th><th>实际取值序号</th></tr></thead>
          <tbody>{view.rows.map(row=><tr key={row.line}><td>{row.line}</td><td>{row.id}</td>
            <td>{[{verified:'还原一致',ambiguous:'多种归属待确认',unconfirmed:'切口待确认',excluded:'已排除或撤回',incomplete:'未核完',unassigned:'未匹配',unverified:'还原待核对',invalid:'输入异常'}[row.status]||'待核对',
              row.wording,...row.reasons.filter(Boolean)].join('，')}</td>
            <td>{selected.flatMap(c=>c.values.map((v,i)=>v.lines.includes(row.line)?cap(c)+'（'+(i+1)+'）':null)).filter(Boolean).join('、')||'—'}</td>
          </tr>)}</tbody></table>
      </div>}
      {!sections.length&&<p>请在右侧勾选需要导出的内容。</p>}
    </article>
  </div>
}

function ExportSettings({desk}){
  const {view,sections,variables,selected,selectSections,selectVariables}=desk
  const hasVariables=sections.some(s=>scoped.has(s)||s==='audit')
  const pickable=key=>key==='actual'?!!view.variables.length:!scoped.has(key)||view.blocks.some(b=>b.section===key)
  return <>
    <div className="v2-row"><h3>内容选择</h3>
      <button className="text-button" onClick={()=>{selectSections(['actual']);selectVariables([desk.active.key])}}
        disabled={!desk.active}>仅导出 {desk.active?.label}</button></div>
    <div className="wd-options">
      {Object.entries(labels).map(([key,title])=><label key={key}>
        <input type="checkbox" checked={sections.includes(key)} disabled={!pickable(key)}
          onChange={()=>selectSections(toggle(sections,key))}/>{title}</label>)}
    </div>
    {hasVariables&&!!view.variables.length&&<>
      <div className="v2-row"><b>选中 {selected.length} 个变量</b>
        <button className="text-button" onClick={()=>selectVariables(selected.length===view.variables.length?[]:view.variables.map(c=>c.key))}>
          {selected.length===view.variables.length?'清空选择':'选择全部变量'}</button></div>
      <div className="wd-options wd-picks">{view.variables.map(c=><label key={c.key}>
        <input type="checkbox" checked={variables.includes(c.key)} onChange={()=>selectVariables(toggle(variables,c.key))}/>
        {view.engine.structures[c.group].label} · {c.label} · {c.values.length} 种
        {c.values.some(v=>v.pending.length>0)&&<small className="v2-warn">待核对</small>}</label>)}</div>
      {sections.includes('definition')&&<small>完整通式定义始终包含全部位点。若只需要单个变量，请使用“仅导出”。</small>}
    </>}
    <label className="wd-format">结构格式
      <select aria-label="Word 结构格式" value={desk.format} onChange={e=>desk.setFormat(e.target.value)}>
        <option value="images">图片版 Word</option>
        <option value="chemdraw" disabled={!view.word_available}>ChemDraw 对象{!view.word_available?'（本机不可用）':''}</option>
      </select>
    </label>
    <div className="wd-proof">
      <b>导出前核对</b>
      <small>结构版 {view.revision.slice(0,8)} · 文字版 {view.serial}</small>
      {view.check.final.changes.filter(c=>sections.includes(c.section)&&(c.section==='definition'||
        c.columns.every(k=>variables.includes(k)))).map(c=><small className="v2-warn" key={c.key}>
        本次所选{labels[c.section]}有人工改动，涉及 {c.lines.length} 条输入
      </small>)}
      {hasVariables&&<span>{selected.length} 个变量 · {selected.reduce((n,c)=>n+c.values.length,0)} 种取值（各变量分别计数）</span>}
      {hasVariables&&selected.map(c=><small key={c.key}>
        {view.engine.structures[c.group].label} · {c.label} · {c.values.length} 种
        {c.values.length===0?' · 缺少实际值':c.values.some(v=>v.pending.length)?
          ' · 待复核 '+[...new Set(c.values.flatMap(v=>v.pending))].join('、'):''}
      </small>)}
      <span>整稿正文待复核 {view.check.final.pending} 条</span>
      <small>核对附表另起一页，也可以独立下载。</small>
      <button className="text-button" disabled={desk.busy||!!view.variables.length&&!variables.length} onClick={e=>desk.download(e,['audit'])}>单独导出核对表</button>
      {sections.includes('audit')&&sections.length>1&&<button className="text-button" disabled={desk.busy}
        onClick={e=>desk.download(e,sections.filter(k=>k!=='audit'))}>只导出正文，不含核对表</button>}
    </div>
  </>
}

function EditorDesk({desk}){
  const {view,active,settings,setSettings}=desk
  return <div className="wd-layout">
    <Navigator desk={desk}/>
    <Paper desk={desk}/>
    <aside className="v2-panel wd-side">
      <div className="wd-tabs">
        <button aria-pressed={settings} onClick={()=>setSettings(true)}>导出设置</button>
        <button aria-pressed={!settings} disabled={!active} onClick={()=>setSettings(false)}>变量与来源</button>
      </div>
      {settings?<ExportSettings desk={desk}/>:active&&<>
        <Values desk={desk} column={active}/>
        <button className="text-button" onClick={()=>desk.workspace.navigate({step:'scope'})}>编辑分层和上位定义</button>
      </>}
    </aside>
  </div>
}

function WorkspaceContent({workspace,path,view,setView,scopeView,inspect}){
  const {root,actor,state:{batch},navigate}=workspace
  const key=JSON.stringify(['writing',actor,root,batch.id])
  const refKey=key+'.cursor'
  const [target,setTarget]=useState(()=>stored(refKey,{}))
  const active=view.variables.find(c=>c.group===target.group&&c.slot===target.slot)||
    view.variables.find(c=>c.key===target.column)||view.variables[0]
  const [dialog,setDialog]=useState(null)
  const [settings,setSettings]=useState(()=>!target.returning)
  useEffect(()=>{if(target.returning)remember(refKey,{...target,returning:false})},[refKey])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const selectionKey=key+'.'+view.revision
  const [format,setFormat]=useState(()=>view.word_available?stored(key+'.format','chemdraw'):'images')
  const [parts,setParts]=useState(()=>stored(selectionKey+'.parts',null))
  const [picks,setPicks]=useState(()=>stored(selectionKey+'.picks',null))
  useEffect(()=>{remember(selectionKey+'.picks',picks)},[selectionKey,picks])
  useEffect(()=>{remember(key+'.format',format)},[key,format])
  const variables=picks||view.variables.map(c=>c.key)
  const selected=view.variables.filter(c=>variables.includes(c.key))
  const sections=parts||[...new Set(['figures','definition',...view.blocks.filter(b=>b.manual).map(b=>b.section)])]
  const paper=useRef()
  const conflicts=view.blocks.filter(b=>b.conflict)
  function changeTarget(column,anchor){
    const next={column:column.key,group:column.group,slot:column.slot,anchor}
    setTarget(next);remember(refKey,next)
  }
  function locate(c,anchor=null){
    const block=view.blocks.find(b=>b.columns.includes(c.key)&&sections.includes(b.section))
    changeTarget(c,anchor||block?.key);setSettings(false)
  }
  useEffect(()=>{
    if(!target.anchor||scopeView||!paper.current)return
    const node=Array.from(paper.current.querySelectorAll('[data-block]')).find(n=>n.dataset.block===target.anchor)
    const dest=node||Array.from(paper.current.querySelectorAll('[data-block]')).find(n=>
      view.blocks.some(b=>b.key===n.dataset.block&&b.columns.includes(active?.key)))
    if(dest)paper.current.scrollTop+=dest.getBoundingClientRect().top-paper.current.getBoundingClientRect().top-65
  },[target.anchor,scopeView])
  function trace(c,line){
    const block=view.blocks.find(b=>b.columns.includes(c.key)&&sections.includes(b.section))
    remember(refKey,{column:c.key,group:c.group,slot:c.slot,anchor:target.anchor||block?.key||'actual:'+c.key,returning:true})
    remember(key+'.trace',{key:c.key,line,from:view.revision,step:scopeView?'scope':'document'})
    navigate({step:'check',line:line||null})
  }
  function selectSections(next){
    setParts(next);remember(selectionKey+'.parts',next)
    setNotice('');setError('')
  }
  async function save(action,body){
    const result=await api(path+action,{method:'POST',body:{digest:view.digest,...body}})
    setView(result)
    setNotice('文字已保存，结构和原始取值保持不变。')
    setError('')
    if(action==='/edit'&&body.action==='write'){
      const block=view.blocks.find(b=>b.key===body.key)
      if(block&&!sections.includes(block.section))selectSections([...sections,block.section])
    }
  }
  async function execute(task){
    if(busy)return
    setError('');setNotice('');setBusy(true)
    try{await task()}catch(e){setError(e.message)}finally{setBusy(false)}
  }
  function download(e,requested=sections){
    e.preventDefault()
    execute(async()=>{
      if(!requested.length)throw new Error('请先选择导出内容。')
      if(view.variables.length&&!variables.length&&requested.some(s=>scoped.has(s)||s==='audit'))throw new Error('请至少选择一个变量以生成取值索引。')
      const response=await fetch('/api'+path+'/word',{method:'POST',headers:{'Content-Type':'application/json','X-Markush-Request':'1'},
        body:JSON.stringify({digest:view.digest,sections:requested,variables,editable:format==='chemdraw'})})
      if(!response.ok){
        const reason=(await response.json().catch(()=>({}))).detail
        throw new Error(typeof reason==='string'?reason:'未能生成文件，请重新核对选项。')
      }
      const mode=response.headers.get('X-Markush-Word-Format')
      if(!['images','chemdraw'].includes(mode))throw new Error('无法确认 Word 结构格式。')
      const link=document.createElement('a')
      const url=URL.createObjectURL(await response.blob())
      const auditOnly=requested.length===1&&requested[0]==='audit'
      link.href=url;link.download=(auditOnly?'核对表-':'通式及实施方案-待核对稿-')+view.revision.slice(0,8)+'.docx'
      link.click();setTimeout(()=>URL.revokeObjectURL(url),30000)
      setNotice(mode==='chemdraw'?'已生成 ChemDraw 对象版，请在桌面端验证编辑保存。':'已生成 Word，结构图为图片。')
    })
  }
  const desk={workspace,view,path,active,busy,download,anchor:target.anchor,locate,trace,settings,setSettings,paper,format,setFormat,
    variables,selected,sections,selectSections,selectVariables:setPicks,save,
    edit:(block,initial)=>setDialog({block,initial}),rename:column=>setDialog({column})}
  return <>
    <div className="v2-row wd-bar">
      <h2>{scopeView?<><Layers size={18}/>分层与范围</>:<><FileText size={18}/>正文与导出</>}</h2>
      <div className="wd-controls">
        {view.history.length>1&&<button className="button secondary small" onClick={()=>setDialog({history:true})}><History size={14}/>文字历史</button>}
        {scopeView?<><button className="button secondary small" onClick={()=>inspect.current?.showScope()}>查看组合与限定</button>
          <button className="button primary small" onClick={()=>navigate({step:'document'})}>编辑正文 <ArrowRight size={15}/></button></>:<>
          <button className="button secondary small" onClick={()=>navigate({step:'scope'})}>分层与范围</button>
          <a className="button primary small" href="#export-document" aria-disabled={busy} onClick={download}>
            <Download size={15}/>{busy?'正在生成 Word…':'导出待核对稿 Word'}</a></>}
      </div>
    </div>
    {error&&<p className="wd-alert" role="alert">{error}</p>}
    {notice&&<p className="wd-success" role="status"><Check size={14}/> {notice}</p>}
    {view.notes.map((note,i)=><p className="wd-alert" key={i}>{note}</p>)}
    {!view.check.text_audit.ok&&<p className="wd-alert">原稿仍存在图文核对问题。{view.check.text_audit.issues.join('，')}</p>}
    {conflicts.length>0&&<div className="wd-alert">{conflicts.length} 处人工文字与结构变更冲突。
      <button className="text-button" onClick={()=>desk.edit(conflicts[0])}>比较下一处</button></div>}
    {view.orphans.map(item=><div key={item.key} className="wd-alert">旧版人工段落已失去对应结构，保留在历史中。{item.text}
      <button className="text-button" onClick={()=>execute(()=>save('/edit',{key:item.key,action:'discard'}))}>确认仅留在历史中</button></div>)}
    {scopeView?<ScopeDesk desk={desk}/>:<EditorDesk desk={desk}/>}
    {dialog?.block&&<ChangeText desk={desk} block={dialog.block} initial={dialog.initial} onClose={()=>setDialog(null)}/>}
    {dialog?.column&&<RenameVariable workspace={workspace} column={dialog.column}
      path={path.replace(/manuscript$/,'variables')} onClose={()=>setDialog(null)}/>}
    {dialog?.history&&<Modal title="文字历史" onClose={()=>setDialog(null)} pending={busy}><div className="wd-form">
      <p>仅恢复本结构版本的文字。当前文字也会留在记录中。</p>
      {view.history.map((item,i)=><div className="v2-row" key={item.serial}>
        <b>记录 {item.serial} · {new Date(item.created*1000).toLocaleString()}</b>
        {i===0?<small>当前</small>:<button className="text-button" disabled={busy} onClick={()=>execute(async()=>{
          await save('/history/'+item.serial,{});setDialog(null)
        })}>恢复此版文字</button>}
      </div>)}
    </div></Modal>}
  </>
}

export default function WritingDesk({workspace,scopeView,inspect}){
  const path=workspace.root+'/revisions/'+workspace.state.version.revision.id+'/workspace/manuscript'
  const [view,setView]=useState(null)
  const [error,setError]=useState('')
  useEffect(()=>{
    const ctl=new AbortController()
    api(path,{signal:ctl.signal}).then(data=>{if(!ctl.signal.aborted)setView(data)})
      .catch(e=>{if(!ctl.signal.aborted)setError(e.message)})
    return ()=>ctl.abort()
  },[path])
  if(error)return <p role="alert">{error}</p>
  if(!view)return <Busy>正在核对实际取值与正文依据…</Busy>
  return <WorkspaceContent {...{workspace,path,scopeView,view,setView,inspect}}/>
}

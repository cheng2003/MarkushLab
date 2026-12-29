import OwnershipChange from './OwnershipChange'
import React, { useState } from 'react'
import { Badge, Field, Mol } from '../../../components/WorkbenchUi'
import Fragment from '../review/AssignmentFragment'
import { Diagram, Highlight } from './CutDiagram'

function Exception({id,excluded,undo,onExclude,previous}) {
  if(undo.has(id))return null
  return <div className="form-strip">
    <button type="button" className="button secondary small" onClick={()=>onExclude(id)}>
      {excluded.has(id)?'取消排除':'本通式不采用此分子'} · {id}
    </button>
    <small>{excluded.has(id)?'已排除。':'本通式暂不采用，'}{previous?.has(id)?'保留原归属「'+previous.get(id).join('、')+'」。':'此编号将回到待分配。'}可取消排除。</small>
  </div>
}

export function AutomaticMatches({labels,rings,variants,assignments,records,ids,excluded,undo,onExclude,previous}) {
  const [query,setQuery]=useState('')
  const held=ids.filter(id=>excluded.has(id))
  const sample=query.trim()||ids[0]
  const index=ids.indexOf(sample)
  return <section className="drawing-list" aria-label="按编号查询匹配结果">
      <div className="form-strip">
        <Field label="查看自动匹配结果"><input type="search" placeholder={ids[0]} value={query} onChange={e=>setQuery(e.target.value)}/></Field>
        <button type="button" className="text-button" disabled={index<1} onClick={()=>setQuery(ids[index-1])}>上一条</button>
        <button type="button" className="text-button" disabled={index<0||index===ids.length-1} onClick={()=>setQuery(ids[index+1])}>下一条</button>
        {held.length>0&&<button type="button" className="text-button" onClick={()=>setQuery(held[(held.indexOf(sample)+1)%held.length])}>查看已排除</button>}
      </div>
      {index<0?<p>自动匹配中没有该编号，请核对完整编号。</p>:<>
        <div className="drawing-sample">
          <Mol compact monochrome smiles={records.get(sample)?.key} alt={'分子 '+sample}/>
          <div><strong>编号 {sample}</strong><div className="drawing-terms">
            {assignments?.[sample]?.map((term,i)=><Fragment {...{labels,rings,term}} ring={variants?.[sample]?.[term]} key={i}/>)}
          </div></div>
        </div>
          {onExclude && <Exception id={sample} {...{ excluded, undo, onExclude, previous }} />}
      </>}
  </section>
}

/** @param {Omit<React.ComponentProps<typeof DrawingFamily>,'family'|'index'|'initiallyOpen'|'compact'|'singleOnly'|'initialSample'> & {families:import('./drawingTypes').Family[]}} input */
export function FamilyReview({families,...props}) {
  const {remaining,resumeAt}=props
  const [index,setIndex]=useState(()=>Math.max(0,families.findIndex(f=>f.ids.some(id=>remaining.has(id)))))
  const [query,setQuery]=useState('')
  const [lastChoice, setLastChoice] = useState(/** @type {string|null} */ (null))
  const [pendingOnly,setPendingOnly]=useState(()=>remaining.size>0)
  React.useEffect(()=>{
    if(!resumeAt)return
    setQuery('')
    setPendingOnly(remaining.has(resumeAt.id))
    setIndex(families.findIndex(f=>f.ids.includes(resumeAt.id)))
  },[resumeAt,families])
  const search=query.trim()
  const prior=pendingOnly&&lastChoice!=null?families.findIndex(f=>f.key===lastChoice):-1
  const exact=search&&pendingOnly&&!remaining.has(search)?families.findIndex(f=>f.ids.includes(search)):-1
  function revisit(i){
    setPendingOnly(false)
    setIndex(i)
    setQuery('')
    setLastChoice(null)
  }
  const options=families.map((family,i)=>{
    const waiting=family.ids.filter(id=>remaining.has(id))
    const matches=(pendingOnly?waiting:family.ids).filter(id=>id.includes(search))
    return {i,family,waiting,matches}
  }).filter(o=>o.matches.length)
  const selected=options.find(o=>o.i===index)
    ||(search&&options.find(o=>o.matches.includes(search)))
    ||options.find(o=>o.i>=index)||options[0]
  const at=options.indexOf(selected)
  const next=options.slice(at+1).concat(options.slice(0,at)).find(o=>o.waiting.length)
  const forward=next||options[at+1]
  const term=selected?.matches.includes(search)?search:selected?.matches[0]
  function reset(){setQuery('');setPendingOnly(false);setIndex(selected?.i??index)}
  const complete=pendingOnly&&!remaining.size
  const allChosen=complete&&families.every(f=>f.ids.every(id=>props.choices.has(id)&&!props.excluded.has(id)&&!props.undo.has(id)))
  if(complete)return <section className="drawing-browser" aria-label="逐类核对">
    <div className="drawing-pager">
      <strong role="status">{allChosen?'已选完 '+families.length+' 类':'已无待选编号'}</strong>
      {prior>=0&&<button type="button" className="text-button" onClick={()=>revisit(prior)}>回看上一类</button>}
      <button type="button" className="button secondary small" onClick={reset}>查看全部类别</button>
    </div>
  </section>
  return <section className="drawing-browser" aria-label="逐类核对">
    <div className="drawing-pager">
      <strong>逐类核对</strong>
      <input type="search" placeholder="按分子编号查找" aria-label="按编号查找要核对的类"
        value={query} onChange={e=>{setQuery(e.target.value);setIndex(-1)}}/>
      <label className="check-inline"><input type="checkbox" checked={pendingOnly}
        onChange={e=>{setPendingOnly(e.target.checked);setIndex(selected?.i??index)}}/>仅看待选</label>
      <div className="drawing-page-actions">
        <button className="button secondary small" type="button" disabled={at<=0&&prior<0}
          onClick={()=>prior>=0?revisit(prior):setIndex(options[at-1].i)}>上一类</button>
        <select value={selected?.i??''} aria-label="选择拆分类别" disabled={!selected}
          onChange={e=>setIndex(Number(e.target.value))}>
          {!selected&&<option value="">没有匹配的类别</option>}
          {options.map(({i,family,waiting})=><option key={family.key} value={i}>
            第 {i+1} 类 · {waiting.length?'待选 '+waiting.length+' 条':'无待选'} · 编号 {family.ids[0]}{family.ids.length>1?' 等':''}
          </option>)}
        </select>
        <span aria-live="polite">{search||pendingOnly?'符合 '+options.length+' 类':'共 '+families.length+' 类'}</span>
        <button className="button secondary small" type="button" disabled={!forward}
          onClick={()=>setIndex(forward.i)}>{next?'下一待选':'下一类'}</button>
      </div>
    </div>
    {exact>=0&&<button type="button" className="text-button" onClick={()=>{setPendingOnly(false);setIndex(exact)}}>
      {search} {props.excluded.has(search)?'已排除':'已处理'} · 查看或改选</button>}
      {selected ? (
        <DrawingFamily
          {...props}
          compact
          initiallyOpen
          singleOnly={false}
          key={selected.family.key + '-' + (search || pendingOnly ? term : '')}
          initialSample={term}
          family={selected.family}
          index={selected.i}
          onChoose={
            /** @param {string[]} ids @param {string|null} key */ (ids, key, single = false) => {
              setIndex(selected.i)
              setLastChoice(selected.family.key)
              props.onChoose(ids, key, single)
            }
          }
        />
      ) : (
        exact < 0 && (
          <div className="drawing-no-match">
            当前条件下没有匹配的分子。
            <button type="button" className="text-button" onClick={reset}>
              查看全部类别
            </button>
          </div>
        )
      )}
  </section>
}

// Keep the same site order across alternatives. Never reorder the underlying assignments.
function bySite(terms){
  const site=term=>{
    const atom=/^X(\d+)=/.exec(term)
    if(atom)return [0,Number(atom[1])]
    const labeled=/^R(\d+)=/.exec(term)
    const sites=labeled?[Number(labeled[1])]:[...term.matchAll(/\[(?:\d+)?\*:(\d+)\]/g)].map(m=>Number(m[1]))
    return [1,sites.length?Math.min(...sites):Number.MAX_SAFE_INTEGER]
  }
  return terms.map(term=>({term,site:site(term)}))
    .sort((a,b)=>a.site[0]-b.site[0]||a.site[1]-b.site[1]).map(row=>row.term)
}

// Only label a family by its bridge when that connection uniquely identifies
// each option and is the same across every member of the family.
function bridgeLabels(family,labels){
  if(family.options.length<2)return []
  const names=family.options.map(o=>{
    const connections=new Set()
    for(const id of family.ids){
      const bridges=(o.assignments[id]||[]).map(term=>[...term.matchAll(/\[(?:\d+)?\*:(\d+)\]/g)].map(m=>Number(m[1])))
        .filter(sites=>sites.length>1)
      if(bridges.length!==1)return null
      connections.add(bridges[0].sort((a,b)=>a-b).map(site=>labels?.['R'+site]||'R'+site).join('、'))
    }
    return connections.size===1?[...connections][0]:null
  })
  return names.every(Boolean)&&new Set(names).size===names.length?names:[]
}

export function DrawingFamily({labels,rings,previous:hasPrevious, family, index, initiallyOpen, compact, singleOnly, initialSample, records, choices, excluded, undo, onChoose, onExclude, untouched, remaining, resumeAt, setResumeAt}) {
  const [open,setOpen] = useState(initiallyOpen)
  const [sample,setSample] = useState(initialSample||family.ids[0])
  const [highlight,setHighlight] = useState(0)
  const bridges=React.useMemo(()=>bridgeLabels(family,labels),[family,labels])
  const differs=term=>family.options.some(o=>!o.assignments[sample]?.includes(term))
  const changedSites=new Set()
  if(!bridges.some(Boolean))for(const option of family.options){
    for(const term of option.assignments[sample]||[]){
      if(!differs(term))continue
      const named=/^([RX]\d+)=/.exec(term)
      if(named)changedSites.add(named[1])
      else for(const m of term.matchAll(/\[(?:\d+)?\*:(\d+)\]/g))changedSites.add('R'+m[1])
    }
  }
  const alignments = family.alignments?.[sample]
  const guided = family.guideFormula
  const [showFormula, setShowFormula] = useState(false)
  const available = family.ids.filter(id=>!excluded.has(id)&&!undo.has(id))
  const editable = available.includes(sample)
  const chosen = available.filter(id=>choices.has(id))
  // A released exception still needs a decision, even though it is no longer untouched.
  const waiting = available.filter(id=>remaining.has(id))
  const pending = available.filter(untouched)
  const excludedCount = family.ids.filter(id=>excluded.has(id)&&!undo.has(id)).length
  const undoCount = family.ids.filter(id=>undo.has(id)).length
  function viewSample(id) {
    setSample(id)
    setHighlight(0)
  }
  const anchor=React.useRef(null)
  React.useEffect(()=>{
    if(!resumeAt||!family.ids.includes(resumeAt.id))return
    setOpen(true)
    viewSample(resumeAt.id)
    const frame=requestAnimationFrame(()=>{
      anchor.current?.focus({preventScroll:true})
      anchor.current?.scrollIntoView({block:'center'})
      setResumeAt(null)
    })
    return ()=>cancelAnimationFrame(frame)
  },[resumeAt,family,setResumeAt])
  return <details className="drawing-family" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary ref={anchor}>{compact?'编号 '+sample:'第 '+(index+1)+' 类'}{(!compact||family.ids.length>1)&&' · '+family.ids.length+' 条'} · {family.options.length} 种拆分方式
      {!!chosen.length&&<Badge tone="good">已选 {chosen.length} 条</Badge>}
      {!!waiting.length&&<Badge tone="warn">待选择 {waiting.length} 条</Badge>}
      {!!excludedCount&&<Badge>已排除 {excludedCount} 条</Badge>}
      {!!undoCount&&<Badge>撤回 {undoCount} 条</Badge>}
      {available.length>chosen.length+waiting.length&&<Badge>暂不采用 {available.length-chosen.length-waiting.length} 条</Badge>}
    </summary>
    {open&&<div className="drawing-family-body">
      <div className="drawing-sample">
            {guided && (
              <div className="match-toggle">
                <strong>{showFormula ? '当前通式' : '原分子 ' + sample}</strong>
                <button className="text-button" type="button" onClick={() => setShowFormula(!showFormula)}>
                  {showFormula ? '看原分子' : '看通式位置'}
                </button>
              </div>
            )}
            {showFormula ? (
              <Diagram
                mode="formula"
                value={guided.core}
                xSites={guided.x_sites || 0}
                alt="拆分对照通式"
                zoom
                onStatus={undefined}
                onMap={undefined}
                onInspect={undefined}
              >
                {(/** @type {{sites: Record<string, number>}} */ map) => (
                  <Highlight
                    catalog={map}
                    parts={[{ atoms: [...changedSites].map((site) => map.sites[site]) }]}
                  />
                )}
              </Diagram>
            ) : (
              <Mol
                compact
                monochrome
                smiles={records.get(sample)?.key}
                atoms={alignments?.[highlight]}
                alt={'分子 ' + sample}
                ownership={undefined}
                onEdit={undefined}
                editLabel={undefined}
              />
            )}
        <div>
          <p>{family.reason==='有多种可回拼的归属，请确认各位置的取值。'
            ?'多种拆分都能还原，请核对取代基位置。':family.reason}</p>
              {!showFormula && alignments?.length > 1 && (
                <div>
            <div className="form-strip">{alignments.map((_,i)=><button type="button" className="text-button" key={i}
              aria-pressed={highlight===i} onClick={()=>setHighlight(i)}>骨架位置示例 {i+1}</button>)}</div>
            <p>高亮部分为可能的骨架位置。采用取值后仍需核对原子位置。</p>
                </div>
              )}
          {(!compact||family.ids.length>1)&&<Field label="查看本类分子"><select value={sample} onChange={e=>viewSample(e.target.value)}>
            {family.ids.map(id=><option key={id} value={id}>{id}{undo.has(id)?'（撤回）':excluded.has(id)?'（已排除）':''}</option>)}
          </select></Field>}
          {family.ids.length>1&&<Field label={'单独调整 '+sample}>
            <select disabled={!editable} value={editable?choices.get(sample)||'':''}
              onChange={(e) => onChoose([sample], e.target.value, true)}>
              <option value="">{editable?(remaining.has(sample)?'待选择':'暂不采用'):undo.has(sample)?'已撤回':'已排除'}</option>
              {family.options.map((option,n)=><option key={option.key} value={option.key}>拆分方式 {n+1}{option.landing_id?' · '+option.scope_label:''}</option>)}
            </select>
          </Field>}
        </div>
      </div>
          {!guided && <Exception id={sample} previous={hasPrevious} {...{ excluded, undo, onExclude }} />}
      {!editable&&available.length>0&&<p role="status">
        {sample} 已{undo.has(sample)?'撤回':'排除'}，请切换分子后再调整拆分方式。
        <button type="button" className="text-button" onClick={()=>viewSample(available[0])}>切换到 {available[0]}</button>
      </p>}
          {editable && !!changedSites.size && (
            <strong className="drawing-site-diff">
              {guided ? '请比较这些位置的取值　' : '编号 ' + sample + ' 的差异位点　'}
              {[...changedSites].map((k) => labels?.[k] || k).join('、')}
            </strong>
          )}
      {editable&&<div className="drawing-options">
        {family.options.map((option,n)=>{
          const selected = chosen.filter(id=>choices.get(id)===option.key)
          const previous = option.suggested_ids || []
          const references = (option.reference_ids?.[sample] || []).filter(id=>!excluded.has(id)&&!undo.has(id))
          const applied = selected.length===available.length
          const changing = available.filter(id=>!untouched(id)&&choices.get(id)!==option.key)
          return <div key={option.key} className={'drawing-option'+(selected.length?' selected':'')}>
            <div className="form-strip">
              {(!compact||option.scope_label||chosen.length>0||pending.length<available.length)&&
                <strong>拆分方式 {n+1}{option.scope_label&&" · "+option.scope_label}</strong>}
              {!!selected.length && <Badge tone="good">已选 {selected.length} 条</Badge>}
                      {guided
                        ? previous.includes(sample) && <span>该分子上次采用</span>
                        : !!previous.length && <span>上次的拆分示例 {previous.length} 条</span>}
              {!!references.length && <details>
                <summary>同批参照 {references.length} 条，仍需确认</summary>
                {references.join('、')}
              </details>}
              {pending.length>0&&pending.length<available.length&&
                <button type="button" className="button secondary small" onClick={()=>onChoose(pending,option.key)}>
                  拆分方式 {n+1} · 仅应用于未选的 {pending.length} 条
                </button>}
              {changing.length>0&&family.ids.length>1
                ? <details key={JSON.stringify([sample,changing,pending])}>
                    <summary>整类改用拆分方式 {n+1} · 替换 {changing.length} 条</summary>
                    <p>将替换已选或暂不采用的编号 {changing.join('、')}。</p>
                    <button type="button" className="button secondary small" onClick={()=>onChoose(available,option.key)}>
                      确认改用拆分方式 {n+1}（{available.length} 条）
                    </button>
                  </details>
                : (pending.length===available.length||!pending.length)&&
                  <button type="button" className="button secondary small"
                    aria-pressed={applied} onClick={e=>{if(e.detail<2)onChoose(available,option.key)}}>
                            {bridges[n] ? '连接 ' + bridges[n] : '采用拆分方式 ' + (n + 1)}
                            {!guided && '（' + available.length + ' 条）'}
                  </button>}
            </div>
            {option.retained_ids?.includes(sample)&&<strong>编号 {sample} · 沿用原稿切口</strong>}
            {option.ownership_changes?.[sample]&&<OwnershipChange id={sample} change={option.ownership_changes[sample]}/>}
            {option.landing_core&&<div className="attachment-option">
              <Mol compact monochrome smiles={option.landing_core} xSites={option.x_sites} alt={'连接图 '+option.landing_id}/>
            </div>}
            <div className="drawing-terms">
              {bySite(option.assignments[sample]).filter(term=>!changedSites.size||differs(term)).map((term,i)=>
                <div key={i} className={differs(term)?'drawing-difference':'drawing-common'}>
                  <Fragment {...{labels,rings,term}} ring={option.ring_variants?.[sample]?.[term]}/>
                </div>)}
            </div>
            {selected.length>0 && <details><summary>本次采用的编号</summary>{selected.join('、')}</details>}
          </div>
        })}
      </div>}
          {!guided && editable && (chosen.length > 0 || (singleOnly && remaining.has(sample))) && (
            <button
              type="button"
              className="text-button"
              onClick={() => onChoose(singleOnly ? [sample] : chosen, null)}
            >
              {singleOnly ? '本轮暂缓 ' + sample : compact ? '本类已选项暂不采用' : '取消本类选择'}
            </button>
          )}
    </div>}
  </details>
}

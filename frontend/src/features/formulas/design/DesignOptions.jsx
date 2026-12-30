import React, {useEffect, useState} from 'react'
import {ArrowRight, GitCompareArrows, PencilLine} from 'lucide-react'
import {Busy, Modal, Mol} from '../../../components/WorkbenchUi'
import BatchReview from '../../../components/BatchReview'
import {formulaStatus,pending,poll,requestFormula,readFormula} from '../../../services/workspaceRequests'
import {DesignTargets} from './DesignTargets'
import { compareDesigns, otherCutsHint } from './designGoals'
import {DesignTransfer,transferPlan} from './DesignTransfer'
import { atomSiteCount, hasVariables } from '../ruleModel'
import './options.css'

// Mirror draft_outline.structure_references. Fixed compounds have their own sequence.
function seriesRef(groups,index){
  const formula=hasVariables(groups[index])
  const n=groups.slice(0,index+1).filter(g=>hasVariables(g)===formula).length
  return formula?'式（I-'+n+'）':'化合物（F'+n+'）'
}

export function useDesignChoice({root,actor,state:{batch,design,slot,designs}}) {
  const key=JSON.stringify(['design-choice',root,actor,batch.id,slot,design?.id])
  /** @typedef {{option:string,index?:number,initial?:boolean,explicit?:boolean,filters?:object}} SavedChoice */
  const [changes, setChanges] = useState(/** @type {Record<string, SavedChoice | undefined>} */ ({}))
  const shelf=design?.result?.shelf
  const groups=design?.result?.candidates.flatMap(c=>c.groups)||[]
  const single=slot==='single'||slot==='extended'
  // Only a separately checked one-group baseline qualifies as a single formula.
  // Its empty ID keeps selections saved before the two lists were separated.
  const initial=single&&groups.length===1&&shelf?.existing?{
    ...shelf.baseline?.[0],...shelf.existing,id:'',name:'单一通式 · 初始方案',
    group:{...groups[0],name:'单一通式 · 初始方案'},
  }:null
  const options=single?(shelf?.options||[]):[]
  const candidates=(initial?[initial,...options]:[...options]).sort(compareDesigns)
  // Before explicit was recorded, only a card click saved an option without filters.
  /** @param {SavedChoice | null} value */
  const picked = (value) => !!value && (value.explicit ?? !value.filters)
  /** @param {string} storageKey @returns {SavedChoice | null} */
  const read = (storageKey) => changes[storageKey] || JSON.parse(sessionStorage.getItem(storageKey) || 'null')
  /** @type {SavedChoice | null} */
  let saved = null
  try {
    saved = read(key)
    if (!saved && slot === 'single' && designs.balanced) {
      const shared = designs.balanced
      const sameJob = shared.id === design?.id
      const algorithm = shared.result?.design?.algorithm
      const sameAlgorithm =
        !shared.legacy &&
        !design?.legacy &&
        Number.isInteger(algorithm) &&
        algorithm === design?.result?.design?.algorithm
      for (const previousGoal of ['single', 'balanced']) {
        const oldKey = JSON.stringify(['design-choice', root, actor, batch.id, previousGoal, shared.id])
        const previous = read(oldKey)
        if (!previous) continue
        if (!sameJob && (!sameAlgorithm || !picked(previous))) continue
        // Initial cards have empty IDs. Check the labelled core and X domains instead.
        const previousGroup = shared.result?.candidates[0]?.groups[0]
        const available = previous.option
          ? candidates.some((item) => item.id === previous.option)
          : previous.initial &&
            initial &&
            previousGroup &&
            initial.group.core === previousGroup.core &&
            atomSiteCount(initial.group) === atomSiteCount(previousGroup) &&
            JSON.stringify(initial.group.atom_choices ?? {}) ===
              JSON.stringify(previousGroup.atom_choices ?? {})
        if (sameJob || available) {
          saved = previous
          break
        }
      }
      if (!saved && sameJob && !shared.result?.design) {
        const old = sessionStorage.getItem(JSON.stringify(['option', root, actor, batch.id]))
        if (old) saved = { option: old }
      }
    }
  } catch {
    /* no saved selection */
  }
  const priorIndex = saved?.index ?? 0
  const index =
    !single && Number.isInteger(priorIndex) && priorIndex >= 0 && priorIndex < groups.length ? priorIndex : 0
  const savedOption=candidates.find(item=>item.id===saved?.option)
  // Results are ranked by the engine. Compare the separately evaluated initial
  // formula as well, without changing a user's explicit preview.
  const choice=savedOption||candidates[0]
  const option=choice?.id||''
  const validOption=single?!!savedOption:saved?.option===''
  /** @param {SavedChoice} value */
  function save(value){
    setChanges(all=>({...all,[key]:value}))
    try{sessionStorage.setItem(key,JSON.stringify(value))}catch{/* in-memory choice only */}
  }
  const view=validOption&&saved?.filters||{}
  return {
    groups,
    options: candidates,
    choice,
    single,
    index,
    view,
    /** @param {object} patch */
    remember: (patch) =>
      save({
        index,
        option,
        initial: choice === initial,
        explicit: !!savedOption && picked(saved),
        filters: { ...view, ...patch },
      }),
    /** @param {string} id */
    choose: (id) => save({ index, option: id, initial: !!initial && id === initial.id, explicit: true }),
    /** @param {number} value */
    setIndex: (value) => save({ index: value, option: '' }),
  }
}

function counts(choice){
  const deferred=[],missing=[]
  for(const row of choice.unresolved){
    const target=['search_limited','calculation_failed','ownership_pending'].includes(row.code)?deferred:missing
    target.push(row)
  }
  const automatic=choice.equivalent?.length?'自动确定归属':'唯一还原'
  return {[automatic]:choice.matched,待确认:choice.ambiguous,未匹配:missing,未算完:deferred}
}

function Domains({group}){
  const terms=Object.entries(group?.atom_choices||{})
  return terms.length?<span className="ds-domains">{terms.map(([key,values])=>key+' 选自 '+values.join(' / ')).join('，')}</span>:null
}

function SingleCard({item,selected,choose,valid,improves}){
  const c=counts(item)
  const includesPending=item.ambiguous.some(id=>item.verified?.includes(id))
  const ownershipOnly=c.未算完.every(row=>row.code==='ownership_pending')
  const issues=[item.ambiguous.length&&'待选拆分方式 '+item.ambiguous.length,
    c.未匹配.length&&'未匹配 '+c.未匹配.length].filter(Boolean)
  return <button className="ds-option ds-single" aria-pressed={selected} onClick={()=>choose(item.id)}>
    <b>{item.name}{improves&&' · 可匹配 '+item.matched.length+' 条'}</b>
    <Mol compact smiles={item.group.core} xSites={item.group.x_sites||Number(!!item.group.x1)} alt={'候选图 '+item.name}/>
    {item.verified&&item.verified.length!==item.matched.length&&<span>可还原 {item.verified.length} / {valid}{includesPending&&'（含待选拆分）'}</span>}
    <span>{item.matched.length>0&&<>{item.equivalent?.length?'自动确定归属':'唯一还原'} {item.matched.length} / {valid} · </>}变量 {item.variables}</span>
    {item.fragments?.rows>0&&<span>固定重原子 {item.fixed} · 已定片段 {item.fragments.distinct} 种</span>}
    {!!issues.length&&<span>{issues.join(' · ')}</span>}
    <Domains group={item.group}/>
    {!!c.未算完.length&&<span>{ownershipOnly?'拆分位置未核完':'未算完'} {c.未算完.length}</span>}
  </button>
}

export function DesignList({workspace,groups,index,choices,switcher}) {
  const {state:{batch,design}}=workspace
  const {choice,options,choose,single,setIndex}=choices
  const remaining=options.filter(item=>item!==choice)
  const shelf=design.result.shelf
  return <aside className="v2-panel v2-side ds-list">
    {switcher}
    <h3><GitCompareArrows size={16}/>{single?'单一通式':'系列分组 · '+groups.length}</h3>
    {single?<>{choice?<SingleCard item={choice} selected choose={choose} valid={batch.valid}/>:
      <small>本轮暂无单一通式候选。</small>}
      {!!remaining.length&&<details className="ds-more">
        <summary>其他候选（{remaining.length}）{otherCutsHint(choice, remaining)}</summary>
        {remaining.map(item=><SingleCard key={item.id} item={item} selected={false} improves={item.matched.length>(choice?.matched.length||0)} choose={choose} valid={batch.valid}/>)}
      </details>}
      {shelf?.notes?.map((note,i)=><small key={i}>{note}</small>)}
      {shelf?.limited&&<small className="v2-warn">{choice?.verified?.length===batch.valid?
        '本轮已找到整批通式，其他切分未全部核算。':'部分搜索尚未完成，当前仅显示已算出的候选。'}</small>}
    </>:<>
      <div className="ds-groups">{groups.map((group,i)=>
        <button key={i} className="ds-option ds-group" aria-pressed={i===index} onClick={()=>setIndex(i)}>
          <b>{seriesRef(groups,i)} · {Object.keys(group.assignments).length} 条</b>
          <Mol compact smiles={group.core} xSites={group.x_sites||Number(!!group.x1)} alt={'分组图 '+group.name}/>
          <span>{group.name}</span>
          <Domains group={group}/>
        </button>)}</div>
      {!groups.length&&<small>本轮暂无可用分组。</small>}
    </>}
  </aside>
}

function AdvancedSearch({workspace,drawing,locked}) {
  const {root,state:{version}}=workspace
  const id=version.revision.id
  const multi=version.revision.data.groups.length>1
  const path=root+'/revisions/'+id+'/total-formula'
  const job=version.total_formula_job
  const [error,setError]=useState('')
  const [waiting,setWaiting]=useState(false)
  const [reply,setReply]=useState(null)
  const [opened,setOpened]=useState(false)
  const result=job?.status==='done'&&reply?.job_id===job.id?reply:null
  const eligible=version.job.result?.exact&&version.job.result.generated_count>1
  useEffect(()=>{
    setError('')
    setReply(null)
    if(!opened||!job?.id||job.status!=='done')return
    return poll(async signal=>{
      const data=await readFormula(path,job.id,signal)
      if(!signal.aborted)setReply(data)
    },e=>setError(e.message))
  },[job?.id,job?.status,path,opened])
  async function search(){
    if(waiting||pending(job))return
    setWaiting(true);setError('');setReply(null);setOpened(false)
    try {
      const sent=await requestFormula(path,'deep')
      workspace.trackFormula(sent.job_id,job?.id)
      setOpened(true)
    } catch(e){setError(e.message)}
    finally{setWaiting(false)}
  }
  return <div className="ds-deep">
    <h3>整稿单一通式</h3>
    {!result&&job?.status!=='done'&&<small role="status">{formulaStatus(version)}</small>}
    {!eligible&&version.job.status==='done'&&!version.job.result?.exact&&
      <button className="text-button" onClick={()=>workspace.navigate({step:'check'})}>去核对基础稿</button>}
    {job?.status==='done'&&!opened&&<button className="text-button" onClick={()=>setOpened(true)}>{multi?'查看跨组搜索':'查看其他切分'}</button>}
    {opened&&job?.status==='done'&&!result&&!error&&<Busy>正在核对候选通式…</Busy>}
    {error&&<p role="alert">{error}</p>}
    {result&&(result.group?<div>
      <Mol smiles={result.group.core} xSites={result.group.x_sites||+!!result.group.x1} alt="单一通式候选"/>
      <p>{result.preferred?'通过本轮计算，仍请核对取代位置。':result.blocked||'该方案仍需核对结构归属及范围。'}</p>
      <button className="text-button" disabled={locked||!!result.blocked}
        onClick={()=>drawing.current.openFormula(result.group,true)}>带入单一通式重新匹配</button>
    </div>:<p>{result.message||'本轮未找到可采用的单一通式。'}</p>)}
    {!version.revision.reviewed_at&&eligible&&<button className="button secondary" onClick={search} disabled={locked||waiting||pending(job)}>
      {multi?'跨组搜索单一通式':'比较其他切分'}</button>}
  </div>
}

function ReasonGroups({rows}){
  const reasons=new Map()
  for(const row of rows){
    const key=JSON.stringify([row.code,row.reason])
    if(!reasons.has(key))reasons.set(key,{reason:row.reason,ids:[]})
    reasons.get(key).ids.push(row.id)
  }
  return Array.from(reasons,([key,{reason,ids}])=>ids.length>8?
    <details key={key}><summary>{reason} · {ids.length} 条</summary><p>{ids.join('、')}</p></details>:
    <p key={key}><b>{ids.join('、')}</b> · {reason}</p>)
}

function DrawingCounts({choice,choices}){
  const {view,remember}=choices
  const confirmedBatch=choice.verified?.length===choice.matched.length+choice.ambiguous.length&&
    !choice.unresolved.length&&choice.ambiguous.length>0
  const filter=view.filter??(confirmedBatch?'待确认':'')
  const open=view.open??!!(choice.unresolved.length+choice.ambiguous.length)
  const rows=Object.entries(counts(choice)).filter(([,ids])=>ids.length)
  if(rows.length===1&&!choice.ambiguous.length&&!choice.unresolved.length)return <details>
    <summary>已匹配编号（{choice.matched.length}）</summary>
    <div className="ds-issues">{choice.matched.join('、')}</div>
  </details>
  return <>
    <div className="ds-counts">
      {rows.map(([name,ids])=><button className="v2-plain" key={name} title={'点击筛选「'+name+'」编号'} aria-pressed={filter===name&&open}
        onClick={()=>remember({open:true,filter:filter===name&&open?'':name})}>{name==='待确认'?'待选拆分方式':name} <b>{ids.length}</b></button>)}
    </div>
    <details open={open} onToggle={e=>{if(e.currentTarget.open!==open)remember({open:!open,filter:''})}}>
      <summary>查看编号和未解决原因</summary>
      <div className="ds-issues">
        {rows.filter(([name,ids])=>filter?name===filter:ids.length>0).map(([name,ids])=>{
          const settled=name==='唯一还原'||name==='自动确定归属'
          if(settled&&!filter&&(choice.unresolved.length||choice.ambiguous.length))return null
          if(settled||name==='待确认')return <p key={name}>{name==='待确认'?'待选拆分方式':name} · {ids.join('、')||'无'}</p>
          return <div key={name}><b>{name} {ids.length} 条</b><ReasonGroups rows={ids}/></div>
        })}
      </div>
    </details>
  </>
}

export function AutoTools({workspace,showGroupSelect,groups,index,setIndex,drawing,locked,choices,comparison}) {
  const {busy,adopt,state:{design,version,batch}}=workspace
  const [confirm,setConfirm]=useState(null)
  const {choice,single}=choices
  const view=single?choice?.group:groups[index]
  const shelf=design?.result?.shelf
  const facts=choice||shelf?.baseline?.[index]
  const plan=transferPlan(batch.records,groups,index,choice)
  const searching=workspace.state.running&&single
  const broader=choice&&choices.options?.find(item=>item.verified?.length>choice.verified?.length)
  const invalid=batch.records.length-batch.valid
  return <>
    <DesignTargets workspace={workspace} choice={choice}/>
    {design?.status==='done'&&<>
      {!!invalid&&<small className="v2-warn">另有 {invalid} 条输入异常，未计入有效分子或对照。</small>}
      {!single&&<>
        <p>整套已分配 {plan.assigned} 条{plan.remaining.length>0&&'，未分配 '+plan.remaining.length+' 条'}</p>
        {plan.remaining.length>0&&<details><summary>查看未分配编号</summary><p>{plan.remaining.map(r=>r.id).join('、')}</p></details>}
        {groups.length>1&&showGroupSelect&&<label className="ds-select">当前组
          <select value={index} onChange={e=>setIndex(Number(e.target.value))}>
            {groups.map((g,i)=><option key={i} value={i}>{seriesRef(groups,i)} · {g.name} · {Object.keys(g.assignments).length} 条</option>)}
          </select>
        </label>}
        {view&&<details><summary>当前组编号 · {plan.members.length} 条</summary>
          <div className="ds-issues">{plan.members.map(r=>r.id).join('、')}</div></details>}
        {!version&&view&&<button className="button primary" disabled={busy} onClick={()=>setConfirm(design.id)}>核对整套分组</button>}
      </>}
      {choice&&<DrawingCounts key={choice.id} choice={choice} choices={choices}/>}
      {choice&&shelf?.workload?.series>1&&<small>
        {choice.source==='representatives'&&'代表分子试算。'}本图还有 {shelf.workload.valid-choice.matched.length} 条有效输入待核。
        分为 {shelf.workload.series} 组可分配 {shelf.workload.grouped} 条，取值和范围另核。
      </small>}
      {broader&&<small className="v2-warn">
        另有方案可还原 {broader.verified.length} 条，其中自动确定 {broader.matched.length} 条。换图前请对照未匹配编号。
      </small>}
      {choice&&Number.isInteger(choice.preview_extras)&&<small className={choice.preview_extras?'v2-warn':''}>
        按本图已定取值自由组合，清单外结构 {choice.preview_extras} 个。保存时按实际限定复核。
      </small>}
      <BatchReview key={design.id+':'+(single?choice?.id:'series')} review={single?choice?.review:shelf?.review}/>
      {choice?.fragments?.rows>0&&<small>
        已确定归属的 {choice.fragments.rows} 条中，按位置需列 {choice.fragments.distinct} 种含重原子的完整片段，
        其中 {choice.fragments.multi_end} 种有多个连接端。最大片段含 {choice.fragments.largest} 个重原子。
        {choice.review_count>0&&<>另有 {choice.review_count} 条待处理，未计入片段统计。</>}
      </small>}
      {!!choice?.equivalent?.length&&<small>其中 {choice.equivalent.length} 条仅涉及等价位置互换，已逐条还原。正文范围另行核对。</small>}
      {view&&<>
        {choice&&<button className="button primary" disabled={locked}
          onClick={()=>{choices.remember({});drawing.current.openFormula(view,true)}}>
          {searching?'预览当前方案 · '+choice.ambiguous.length+' 条待选':'预览匹配结果'} <ArrowRight size={15}/></button>}
        <button className="button secondary" disabled={locked} onClick={()=>{if(choice)choices.remember({});drawing.current.openCanvas(null,view)}}>
          <PencilLine size={16}/>编辑候选通式</button>
        <DesignTransfer key={choice?.id||index} {...{plan,choice,choices,comparison,workspace}} group={view}/>
        {facts&&<details className="ws-advanced"><summary>结构分析详情</summary>
        {choice?.origin&&<small>{choice.origin}。{choice.reason}</small>}
        {choice?.fragments?.rows>0&&<small>单个位置最多 {choice.fragments.max_per_site} 种片段，
          去重前共出现 {choice.fragments.occurrences} 次。氢、直连、条件缺位及原子变量单独核对。</small>}
        <div className="ds-counts"><span>固定重原子 <b>{facts.fixed}</b></span><span>环 <b>{facts.rings}</b></span><span>变量 <b>{facts.variables}</b></span></div>
        {!!facts?.sites?.length&&<small>核对位置 · {facts.sites.join('、')}</small>}
        {choice?.matched.length>0&&choice.outside_max!=null&&<small>自动确定归属的分子中，母核外平均 {choice.outside_mean} 个重原子，最多 {choice.outside_max} 个。</small>}
        </details>}
      </>}
      {!view&&!single&&<p>没有可用候选，可改用已有通式或代表分子。</p>}
    </>}
    {version&&single&&<AdvancedSearch key={version.revision.id} {...{workspace,drawing,locked}}/>}
    {confirm&&confirm===design?.id&&!version&&!single&&!choice&&<Modal title="核对整套分组" onClose={()=>setConfirm(null)} pending={busy}>
      <div className="dialog-form"><p>采用全部 {groups.length} 组，共 {plan.assigned} 条。
        {plan.remaining.length>0&&<strong className="v2-warn">未分配 {plan.remaining.length} 条。</strong>}
        {invalid>0&&<strong className="v2-warn">输入异常 {invalid} 条。</strong>}</p>
        <div className="ds-review-groups">{groups.map((g,i)=><details key={g.name}>
          <summary>{seriesRef(groups,i)} · {Object.keys(g.assignments).length} 条 · {g.name}</summary>
          <p>{Object.keys(g.assignments).join('、')}</p>
        </details>)}</div>
        <button className="button primary" disabled={busy} onClick={()=>{setConfirm(null);adopt(confirm)}}>创建基础稿</button></div>
    </Modal>}
  </>
}

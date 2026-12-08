import React, { useEffect, useRef, useState } from 'react'
import { ArrowRight, Download, ExternalLink } from 'lucide-react'
import { api, fileUrl, kindName, shortId, structureUrl } from './api'
import { Badge, Busy, Field, Modal, Mol } from './common'
import Materials, { MaterialUpload, documentStatus } from './materials'
import { RuleEditor } from './structures'

const relation = {independent:'独立项',subset:'母项的真子集',equal:'与母项范围相同',
  outside_parent:'超出母项',empty:'空范围',partial:'范围关系待人工核对'}
const evidenceRole = {case:'参考案例',support:'本案依据'}
const changes = [['added','新增'],['retained','保留'],['removed','移除']]
const referenceCategories = [['case',kindName.case]]

function Reference({project, item, expanded=false}) {
  if (!item?.document_id) return <p className="muted">{item?.title||'原件引用不可用'}</p>
  return <div className="layer-reference">
    <div className="form-strip">
      <Badge>{evidenceRole[item.kind]}</Badge>
      <strong>{item.title} · {item.label}</strong>
      <a target="_blank" rel="noreferrer" href={fileUrl(project,item.document_id,item.page)}>
        原件第 {item.page} 页 <ExternalLink size={13}/></a>
    </div>
    {item.excerpt&&<details className="layer-excerpt" open={expanded||undefined}>
      <summary>{item.text_source==='ocr'?'查看 OCR 摘录（需回查原件）':item.text_source==='llm_ocr'?'查看 AI 原页精读（可回查原件）':'查看原文摘录'}</summary>
      <p>{item.excerpt}</p>
    </details>}
  </div>
}

function ProgramDraftNotice({explanation, model}) {
  return <div className="alert warn layer-program-notice" role="status">
    <strong>为什么自动收窄</strong>
    <p>模型回复里没有给出可执行的位点限定或取代基组合。下方草稿由工作台按基础稿已有组合生成。</p>
    {explanation?.notes?.length>0?<div>
      <strong>模型说明{model&&` · ${model}`}</strong>
      {explanation.notes.map(note=><p key={note}>{note}</p>)}
    </div>:<p>{explanation?'模型未附具体说明。':'这条历史记录未保存模型原回复，无法查看当时的具体说明。'}</p>}
  </div>
}

function GeneralReferences({project,refs,layerNotes=[]}) {
  const assigned=new Set(layerNotes.flatMap(note=>note.evidence_ids))
  const general=refs.filter(ref=>!assigned.has(ref.id))
  if (!general.length) return null
  return <details className="layer-general-references">
    <summary>草稿引用 · 未定位到具体条款</summary>
    {general.map(item=><Reference key={item.id} {...{project,item}}/>)}
  </details>
}

function Structures({items,inputIds}) {
  return <div className="layer-molecules">{items.map(smiles=><div key={smiles} className="layer-molecule">
    <Mol compact monochrome smiles={smiles}/>
    {inputIds[smiles]&&<strong>输入编号 {inputIds[smiles].join('、')}</strong>}
    <code>{smiles}</code>
  </div>)}</div>
}

function DraftPaper({draft}) {
  if (!draft?.body?.length) return null
  const figures = new Map((draft.fragments || []).map(item => [item.label, item]))
  const definition = block => {
    if (!block.display_parts) return block.text
    return block.display_parts.map((part, index) => 'text' in part ? part.text :
      <span className={'draft-structure-options'+(part.multiline?' multiline':'')} key={index}>{part.structures.map(({label, separator}, option) => {
        const fragment = figures.get(label)
        return <span className="draft-structure-option" key={option}>
          {fragment && <span className="draft-structure-button" data-size={fragment.size}>
            <img src={structureUrl(fragment.smiles, null, true, 0, true)} alt={label} loading="lazy"/>
          </span>}
          {separator && <span>{separator}</span>}
        </span>
      })}</span>)
  }
  return <div className="draft-paper layer-draft-paper">
    {draft.body.map((block,index)=>{
      if (block.kind==='text') return <p key={index} className={'draft-line '+block.role}>{definition(block)}</p>
      if (block.kind==='formula') return <figure className="draft-formula" key={index}>
        <Mol smiles={block.smiles} xSites={block.x_sites} monochrome alt={block.label+'结构式'}/>
        <figcaption><span className="chip selected">{block.label}</span></figcaption>
      </figure>
      return <div className="draft-figure-grid" key={index}>{block.figures.map(item=><figure key={item.group}>
        <Mol smiles={item.smiles} monochrome alt={item.label+'结构式'}/><figcaption>{item.label}</figcaption>
      </figure>)}</div>
    })}
  </div>
}

function DraftDetails({draft,upper=false}) {
  if (!draft?.body?.length) return null
  return <details className="layer-draft-details" open>
    <summary>{upper?'实施方案正文与结构图':'权利要求正文与结构图'}</summary>
    <p className="draft-scope-note">{upper?'逐图核对以基础稿片段为准。上位类别及完整化合物范围供 IP 复核。':
      '正文按位点列举片段。分层结果依据已记录的结构，位点搭配范围待 IP 复核。'}</p>
    <DraftPaper draft={draft}/>
  </details>
}

function RulesEditorModal({root, identifier, onClose, onApplied}) {
  const [text,setText]=useState('')
  const [defaultText,setDefaultText]=useState('')
  const [loading,setLoading]=useState(true)
  const [saving,setSaving]=useState(false)
  const [error,setError]=useState('')

  useEffect(()=>{
    let alive=true
    api(root+'/layering/rules')
      .then(data=>{
        if (!alive) return
        setText(JSON.stringify(data.rules,null,2))
        setDefaultText(JSON.stringify(data.default_rules,null,2))
      })
      .catch(err=>{if(alive)setError(err.message)})
      .finally(()=>{if(alive)setLoading(false)})
    return()=>{alive=false}
  },[root])

  async function saveAndRun(event) {
    event.preventDefault()
    setError('');setSaving(true)
    try {
      let parsed
      try {parsed=JSON.parse(text)} catch {throw new Error('规则库 JSON 格式有误，请检查括号与逗号。')}
      const updated=await api(root+'/layering/upper/'+identifier+'/regeneralize',{
        method:'POST',body:{rules:parsed,save_rules:true},
      })
      onApplied(updated)
      onClose()
    } catch(err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  return <Modal title="编辑上位概括规则库（rules.json）" onClose={()=>{if(!saving)onClose()}}>
    <form className="dialog-form" onSubmit={saveAndRun}>
      <p className="muted">可直接调整 <code>l3_rules</code> 中的碳数/元数约束，或在 <code>custom_rules</code> 中新增 SMARTS 规则，保存后立即重新概括，无需重跑大模型。</p>
      {loading?<Busy>正在读取规则库…</Busy>:<>
        <Field label="规则库 JSON">
          <textarea className="code-area" rows={16} value={text} onChange={e=>setText(e.target.value)} spellCheck={false}/>
        </Field>
        {error&&<div className="alert error" role="alert">{error}</div>}
        <div className="modal-footer">
          <button type="button" className="button secondary small" disabled={saving||!defaultText}
            onClick={()=>{setText(defaultText);setError('')}}>恢复默认规则</button>
          <button type="submit" className="button primary small" disabled={saving}>
            {saving?'正在重新概括…':'保存并重新概括'}
          </button>
        </div>
      </>}
    </form>
  </Modal>
}

function GeneralizationVariable({formulaLabel, entry, isSub=false, onToggleSplit, busy=false}) {
  const suggestGroups=(entry.l3_categories||[]).filter(cat=>cat.suggest?.length>0)
  const dropped=entry.l3_without_support||[]
  const splitActive=Boolean(entry.split_signal?.active)
  return <div className={'gen-var'+(isSub?' gen-sub-var':'')}>
    <div className="gen-var-head">
      <strong>{formulaLabel&&!isSub?`${formulaLabel} · `:''}{entry.variable}</strong>
      <Badge tone={entry.uncovered?.length?'warn':'good'}>
        {entry.total_count?`L3 覆盖 ${entry.covered_count}/${entry.total_count} (${entry.coverage_pct}%)`:'仅 H'}
      </Badge>
    </div>
    <div className="gen-l3-list">
      {(entry.l3_categories||[]).map(cat=><span className="gen-l3-chip" key={cat.id}>
        <span>{cat.name}</span>
        <em>{cat.matched_count}</em>
        {cat.heteroatom_note&&<small>{cat.heteroatom_note}</small>}
        {cat.substituted_by?.length>0&&<small>任选被 {cat.substituted_by.join('、')} 取代</small>}
        {cat.deuterated&&<small>任选含 D</small>}
      </span>)}
      {entry.has_h&&<span className="gen-l3-chip gen-l3-h"><span>H</span></span>}
      {!entry.l3_categories?.length&&!entry.has_h&&<span className="muted">暂无匹配的默认 L3 类别</span>}
    </div>
    {entry.split_signal&&<div className="alert warn gen-split-alert">
      <div className="gen-var-head">
        <p>{entry.split_signal.message}</p>
        {!isSub&&onToggleSplit&&entry.split_key&&<button type="button" className="button secondary small"
          disabled={busy} onClick={()=>onToggleSplit(entry.split_key)}>
          {splitActive?'取消按连接方式分句':'按连接方式分句'}
        </button>}
      </div>
      {entry.split_signal.groups?.length>0&&<div className="gen-l3-list">
        {entry.split_signal.groups.map(grp=><span className="gen-l3-chip gen-l3-h" key={grp.mode}>
          <span>{grp.label}</span><em>{grp.count}</em>
          {grp.l3_names?.length>0&&<small>{grp.l3_names.join('、')}</small>}
        </span>)}
      </div>}
    </div>}
    {entry.uncovered?.length>0&&<div className="gen-uncovered">
      <strong>未覆盖片段（{entry.uncovered.length} 项 · 可在规则库放宽约束/新增规则或人工核对）</strong>
      <div className="layer-molecules upper-fragment-grid">
        {entry.uncovered.map(item=><div className="layer-molecule" key={item.smiles}>
          <Mol compact monochrome substituent smiles={item.smiles} alt={entry.variable+' 未覆盖片段'}/>
          {item.input_ids?.length>0&&<span>输入编号 {item.input_ids.join('、')}</span>}
          <small className="muted">{item.reason}</small>
        </div>)}
      </div>
    </div>}
    {suggestGroups.length>0&&<details className="gen-suggest">
      <summary>常见成员参考（仅参考，不进正文）</summary>
      <ul>{suggestGroups.map(cat=><li key={cat.id}><strong>{cat.name}</strong>：{cat.suggest.join('、')}</li>)}</ul>
    </details>}
    {dropped.length>0&&<details className="gen-suggest">
      <summary>已剔除无实施例支撑的 L3 类别（{dropped.length} 个 · 未进正文）</summary>
      <p>{dropped.join('、')}</p>
    </details>}
  </div>
}

function GeneralizationPanel({draft, generalization, onOpenRules, onToggleSplit, busy=false}) {
  if (!generalization?.groups?.length) return null
  const summary=generalization.summary||{}
  return <details className="layer-draft-details gen-panel">
    <summary className="gen-summary">
      <span>上位概括规则核对</span>
      <Badge tone={summary.uncovered_fragments?'warn':'good'}>
        L3 覆盖 {summary.covered_fragments||0}/{summary.total_fragments||0} ({summary.coverage_pct??100}%)
      </Badge>
      {summary.uncovered_fragments>0&&<Badge tone="warn">{summary.uncovered_fragments} 项待核对</Badge>}
    </summary>
    <div className="gen-body">
      <div className="gen-var-head">
        <p className="muted">
          基于 {generalization.rule_count} 条上位规则自动归类。无实施例支撑的类别及 suggest 常见成员均不写入正文。
        </p>
        {onOpenRules&&<button type="button" className="button secondary small" disabled={busy} onClick={onOpenRules}>
          编辑规则库并重跑
        </button>}
      </div>
      {generalization.groups.map(group=>{
        const formulaLabel=draft.structures?.[group.group]?.label||group.group
        return <div className="gen-group" key={group.group}>
          {group.variables.map(entry=><React.Fragment key={group.group+'-'+entry.variable}>
            <GeneralizationVariable formulaLabel={formulaLabel} entry={entry} onToggleSplit={onToggleSplit} busy={busy}/>
            {(entry.sub_variables||[]).map(sub=><GeneralizationVariable key={entry.variable+'-'+sub.variable} entry={sub} isSub/>)}
          </React.Fragment>)}
        </div>
      })}
    </div>
  </details>
}

function PatentGuidancePanel({project, draft, guidance, refs}) {
  const styles=guidance?.style_notes||[]
  const plans=guidance?.site_plans||[]
  if (!styles.length&&!plans.length) return null
  return <details className="layer-draft-details gen-panel">
    <summary className="gen-summary">
      <span>参考专利分层借鉴</span>
      <Badge tone="good">{styles.length+plans.length} 条依据</Badge>
    </summary>
    <div className="gen-body">
      {styles.map((item,idx)=><div className="gen-var" key={'style-'+idx}>
        <p>{item.note}</p>
        {(item.case_ids||[]).map(id=><Reference key={id} project={project} item={refs.get(id)}/>)}
      </div>)}
      {plans.map((plan,idx)=>{
        const formulaLabel=draft.structures?.[plan.group]?.label||plan.group
        return <div className="gen-var" key={'plan-'+idx}>
          <div className="gen-var-head">
            <strong>{formulaLabel} · {plan.variable}</strong>
            {plan.preferred_l3?.length>0&&<Badge tone="good">优选收窄：{plan.preferred_l3.join('、')}</Badge>}
          </div>
          {plan.note&&<p>{plan.note}</p>}
          {(plan.case_ids||[]).map(id=><Reference key={id} project={project} item={refs.get(id)}/>)}
        </div>
      })}
    </div>
  </details>
}

function UpperDraft({project,root,identifier,value,onUpdated}) {
  const {draft,upper,references}=value
  const [rulesOpen,setRulesOpen]=useState(false)
  const [regenBusy,setRegenBusy]=useState(false)
  const [regenError,setRegenError]=useState('')
  const refs=new Map(references.map(ref=>[ref.id,ref]))
  const guidance=upper.patent_guidance||{}
  const guidanceRefs=[...(guidance.style_notes||[]),...(guidance.site_plans||[])].flatMap(item=>item.case_ids||[])
  const used=new Set([...upper.definitions.flatMap(item=>[...item.case_ids,...(item.support_ids||[])]),...guidanceRefs])
  const claimLinks=upper.case_claim_links||[]
  const paired=new Set(claimLinks.flatMap(link=>[link.parent_id,link.child_id]))
  const otherRefs=references.filter(ref=>!used.has(ref.id)&&!paired.has(ref.id))
  const genSummary=upper.generalization?.summary

  async function toggleSplit(splitKey) {
    setRegenError('');setRegenBusy(true)
    try {
      const current=new Set(upper.generalization?.split_variables||[])
      if (current.has(splitKey)) current.delete(splitKey)
      else current.add(splitKey)
      const next=await api(root+'/layering/upper/'+identifier+'/regeneralize',{
        method:'POST',body:{split_variables:[...current]},
      })
      onUpdated?.(next)
    } catch(err) {
      setRegenError(err.message)
    } finally {
      setRegenBusy(false)
    }
  }

  return <>
    <div className="form-strip">
      <h3>上位分层实施方案草稿</h3>
      {genSummary&&<Badge tone={genSummary.uncovered_fragments?'warn':'good'}>
        L3 覆盖 {genSummary.coverage_pct??100}%
      </Badge>}
      <a className="button primary small" href={'/api'+root+'/layering/upper/'+identifier+'/word?chemdraw=true&image_fallback=true'}>
        <Download size={16}/>导出 Word
      </a>
    </div>
    {upper.notice&&<p className="alert warn" role="status">{upper.notice}</p>}
    {regenError&&<p className="alert error" role="alert">{regenError}</p>}
    <DraftDetails draft={draft} upper/>
    <GeneralizationPanel draft={draft} generalization={upper.generalization}
      onOpenRules={()=>setRulesOpen(true)} onToggleSplit={toggleSplit} busy={regenBusy}/>
    <PatentGuidancePanel project={project} draft={draft} guidance={guidance} refs={refs}/>
    {rulesOpen&&<RulesEditorModal root={root} identifier={identifier}
      onClose={()=>setRulesOpen(false)} onApplied={next=>onUpdated?.(next)}/>}
    {upper.definitions.length>0&&<details className="layer-draft-details gen-panel">
      <summary className="gen-summary">
        <span>骨架拆分与原件核对</span>
        <Badge>{upper.definitions.length} 组嵌套定义</Badge>
      </summary>
      <div className="gen-body">
        {upper.definitions.map(item=><details className="layer-claim" key={item.id}>
          <summary>{draft.structures[item.group].label} R{item.site} · 核对 {item.options.length} 种片段与案例</summary>
          <p>{item.reason}</p>
          {item.category_max>0&&<p className="muted">上位类别的文字范围待核对本案支持。</p>}
          {item.range_source_warning&&<p className="alert warn">{item.range_source_warning}</p>}
          {[...item.case_ids,...(item.support_ids||[])].map(id=><Reference key={id} project={project} item={refs.get(id)}/>)}
          <div className="layer-molecules upper-fragment-grid">{item.options.flatMap(option=>option.fragments.map(fragment=>
            <div className="layer-molecule" key={fragment.smiles}>
              <Mol compact monochrome substituent smiles={fragment.smiles} alt={'R'+item.site+' 具体结构'}/>
              <span>输入编号 {fragment.input_ids.join('、')}</span>
            </div>))}
          </div>
        </details>)}
      </div>
    </details>}
    {claimLinks.length>0&&<details className="layer-general-references">
      <summary>参考专利的母项与从属项</summary>
      {claimLinks.map(link=>{
        const parent=refs.get(link.parent_id)
        const child=refs.get(link.child_id)
        return <details key={link.parent_id+'-'+link.child_id}>
          <summary>{parent.label} → {child.label}</summary>
          <Reference {...{project}} item={parent}/>
          <Reference {...{project}} item={child}/>
        </details>
      })}
    </details>}
    {otherRefs.length>0&&<details className="layer-general-references">
      <summary>检索到的参考页</summary>
      {otherRefs.map(item=><Reference key={item.id} {...{project,item}}/>)}
    </details>}
  </>
}

function LayerResults({project, comparison, result, draft, layerNotes, refs=[]}) {
  if (!comparison) return <GeneralReferences {...{project,refs,layerNotes}}/>
  return <details className="layer-draft-details layer-result-details">
    <summary>分层结果</summary>
    <Comparison {...{project,comparison,result,draft,layerNotes,refs}}/>
    <GeneralReferences {...{project,refs,layerNotes}}/>
  </details>
}

export function Comparison({comparison,result,draft,project,layerNotes=[],refs=[]}) {
  if (!comparison) return null
  const ranges = new Map(result.claim_ranges.map((row,index)=>[row.claim_id,{...row,number:index+1}]))
  const notes = new Map(layerNotes.map(note=>[note.claim_id,note]))
  const sources = new Map(refs.map(ref=>[ref.id,ref]))
  const number = id => ranges.get(id)?.number || id
  return <div className="layer-comparison">
    {!project&&<h3>改前与改后</h3>}
    {!comparison.complete&&<p className="alert warn">{result.scope==='open'?
      '部分核算。以下只比较列明的通式及整组取代基组合。自由文字限定及其对保护范围的影响待 IP 复核。':
      '核算尚不完整。以下差异只涉及已回拼的结构，请核对范围提示。'}</p>}
    {!project&&<p className="muted">结构按身份比较。已有条款对照改前版本，新增从属项对照其直接母项。</p>}
    {comparison.claims.map(row=>{
      const current=ranges.get(row.claim_id)
      const label=draft?.claims[current.number-1]
      const formulas=label?.formulas.map(key=>draft.structures[key].label).join('、')
      const note=notes.get(row.claim_id)
      const beforeCount=row.retained.length+row.removed.length
      const parentExcluded=current.parent_excluded_smiles||[]
      const repeatsParentExclusions=project&&parentExcluded.length===row.removed.length&&
        parentExcluded.every((smiles,index)=>smiles===row.removed[index])
      return <article className="layer-claim" key={row.claim_id}>
        <div className="form-strip"><strong>权利要求 {current.number}{formulas?' · '+formulas:''}</strong>
          {current.parent&&<span>引用权利要求 {number(current.parent)}</span>}
          <Badge tone={current.relation==='subset'?'good':''}>{current.structure_count} 个结构 · {relation[current.relation]}</Badge></div>
        {note&&<p>{note.text}</p>}
        {project&&current.parent&&(note?.evidence_ids.length?
          <div className="layer-claim-references">{[...new Set(note.evidence_ids)].map(id=>
            <Reference key={id} project={project} item={sources.get(id)}/>)}</div>:
          <p className="muted">该条未记录对应的原件引用。</p>)}
        {(!project||beforeCount!==current.structure_count)&&<p>改前 {beforeCount} 个 → 改后 {current.structure_count} 个</p>}
        <div className="layer-changes">{changes.filter(([key])=>!project||row[key].length>0&&
          !(key==='removed'&&repeatsParentExclusions)).map(([key,title])=>
          <details key={key} open={!project&&key!=='retained'&&row[key].length>0 || undefined}>
          <summary>{title} {row[key].length}</summary>
          {row[key].length?<Structures items={row[key]} inputIds={comparison.input_ids}/>:<span className="muted">无</span>}
        </details>)}</div>
        {parentExcluded.length>0&&<details className="layer-excluded">
          <summary>{project?'相对母项排除':'相对本版直接母项排除'} {parentExcluded.length} 个</summary>
          <Structures items={parentExcluded} inputIds={comparison.input_ids}/>
        </details>}
        {!!current.outside_parent_smiles?.length&&<details open className="layer-excluded">
          <summary>超出本版直接母项 {current.outside_parent_smiles.length} 个</summary>
          <Structures items={current.outside_parent_smiles} inputIds={comparison.input_ids}/>
        </details>}
      </article>
    })}
  </div>
}

export default function Layering({project,data,version,selectedRefs,setSelectedRefs,reviewable,run,refresh,openEditor,onLatest,onStructure,onHistory,onPrior,onRestore}) {
  const root='/projects/'+project
  const [preview,setPreview]=useState(null)
  const [previewError,setPreviewError]=useState('')
  const [retry,setRetry]=useState(0)
  const [dialog,setDialog]=useState(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [progress,setProgress]=useState(null)
  const [focusDoc,setFocusDoc]=useState(null)
  const materials=useRef(null)
  const revision=version?.revision
  const result=version?.job.result
  const current=revision?.id===data.project.head_id
  const active=current&&revision&&(revision.stage===2||revision.stage===1&&revision.reviewed_at)
  const openOpinions=data.opinions.filter(row=>(row.task==='layering'||row.task==='upper_layering')&&
    row.status==='open'&&row.revision_id===revision?.id)
  const latestUpper=openOpinions.find(row=>row.task==='upper_layering')
  const latestCombo=openOpinions.find(row=>row.task==='layering')
  const [opinionTab,setOpinionTab]=useState(null)
  const selected=(opinionTab==='upper_layering'&&latestUpper)||(opinionTab==='layering'&&latestCombo)||openOpinions[0]
  const isUpper=selected?.task==='upper_layering'
  const application=revision?.data.layering_application
  const selectedCase=selectedRefs.filter(ref=>ref.kind==='case')
  const selectedSupport=selectedRefs.filter(ref=>ref.kind==='support')
  const generateAvailable=(data.layering_auto||data.deepseek_layering)&&revision?.stage===1
  const referenceDocuments=data.documents.filter(doc=>doc.kind==='case')
  const hasCase=referenceDocuments.some(doc=>doc.status==='ready'&&!doc.indexing)
  const upperJob=data.jobs?.find(item=>item.kind==='upper_layering'&&item.target===revision?.id)
  const upperPending=upperJob?.status==='queued'||upperJob?.status==='running'
  const models=data.layering_models||[]
  const [model,setModel]=useState(()=>{
    try {return localStorage.getItem('markush.upper.model')||''} catch {return ''}
  })
  const modelName=id=>models.find(item=>item.id===id)?.name||({'deepseek-flash':'DeepSeek Flash'}[id])||id

  useEffect(()=>{
    let alive=true
    setPreview(null);setPreviewError('')
    if (active&&selected) api(root+(isUpper?'/layering/upper/'+selected.id:'/layering/'+selected.id+'/preview'))
      .then(value=>{if(alive)setPreview({id:selected.id,value})})
      .catch(error=>{if(alive)setPreviewError(error.message)})
    return()=>{alive=false}
  },[root,active,selected?.id,isUpper,retry])

  useEffect(()=>{
    if (model&&!models.some(item=>item.id===model)) setModel('')
  },[model,models])

  useEffect(()=>{
    try {localStorage.setItem('markush.upper.model',model)} catch {}
  },[model])

  function showMaterials(targetId=null) {
    const id=typeof targetId==='string'?targetId:(referenceDocuments[0]?.id||null)
    if (id) setFocusDoc(prev=>({id,seq:(prev?.seq||0)+1}))
    materials.current.open=true
    materials.current.scrollIntoView({block:'start',behavior:'smooth'})
  }
  function openDialog(type) {
    setError('');setDialog(type)
  }

  async function submit(action) {
    setError('');setBusy(true)
    try {await action();setDialog(null);await refresh();window.scrollTo(0,0)}
    catch(error){setError(error.message)}
    finally {setBusy(false)}
  }

  function generateDraft() {
    return submit(async()=>{
      const chosenModel=models.find(item=>item.id===model)
      const payload={revision_id:revision.id}
      if (chosenModel) payload.model=chosenModel.id
      await api(root+'/layering/upper?background=true',{method:'POST',body:payload})
    })
  }

  function editRules() {
    const rules=structuredClone(revision.data)
    delete rules.layering_application
    rules.title='分层权利要求草稿'
    rules.reason=''
    rules.case_evidence_ids=[...new Set([...rules.case_evidence_ids,...selectedCase.map(ref=>ref.id)])]
    rules.support_evidence_ids=[...new Set([...rules.support_evidence_ids,...selectedSupport.map(ref=>ref.id)])]
    setDialog({rules})
  }

  if (!active && revision?.stage!==2) return <section className="panel"><div className="panel-head">
    <div><h2>分层撰写</h2><p>请先完成基础草稿的覆盖核算，并由项目审核人确认版本。</p></div>
    <button className="button secondary small" onClick={onStructure}>查看基础草稿</button></div></section>

  const tested=preview?.id===selected?.id?preview?.value:null
  const isLayered=revision.stage===2
  const confirmed=revision.reviewed_at
  const findings=result?[...result.issues,...result.pending,...result.claim_issues,...(result.claim_blockers||[])]:[]
  const uniqueFindings=[...new Map(findings.map(item=>[JSON.stringify([item.claim_id,item.id,item.reason]),item])).values()]
  const reviewBlocked=!result||result.issues.length||result.pending.length||result.unassigned_ids.length||result.missing_ids.length||
    result.claim_blockers?.length||result.scope==='finite'&&(!result.complete||result.claim_issues.length)
  return <div className="layer-workspace">
    <section className="panel">
      <div className="panel-head"><div><h2>分层撰写</h2>
        <p>{isLayered?'分层稿':'已确认基础稿'} {shortId(revision.id)}{isLayered&&' · 改前版本 '+shortId(revision.parent_id)}</p></div>
        <div className="toolbar">
          {isLayered&&current&&<button type="button" className="button secondary small" disabled={busy}
            onClick={editRules}>编辑分层稿</button>}
          {isLayered&&result&&<a className="button secondary small" href={'/api'+root+'/revisions/'+revision.id+'/word'}><Download size={16}/>导出 Word</a>}
          {confirmed&&<Badge tone="good">{revision.reviewed_locally?'本机已确认':'IP 已确认'}</Badge>}
          {isLayered&&!confirmed&&<Badge tone="warn">待 IP 确认</Badge>}
        </div>
      </div>
      <div className="panel-padding stack">
        {isLayered&&<>
          {result?<>
            <DraftDetails draft={version.layering_draft}/>
            <LayerResults key={revision.id} comparison={version.layering_comparison} result={result} draft={version.layering_draft}
              project={project} layerNotes={application?.layers} refs={version.references}/>
          </>:
            version.job.status==='failed'?<div className="alert error">
              {version.job.error}<button className="text-button" onClick={()=>run(async()=>{
                await api(root+'/jobs/'+version.job.id+'/retry',{method:'POST'});await refresh()
              })}>重试核算</button>
            </div>:<Busy>正在核算分层草稿…</Busy>}
          {!!result?.missing_ids.length&&<p className="alert warn">独立项漏覆盖基础编号 {result.missing_ids.join('、')}。</p>}
          {uniqueFindings.length>0&&<ul className="layer-findings">{uniqueFindings.map((item,index)=><li key={index}>
            {item.claim_id||item.id||item.group} {item.reason}</li>)}</ul>}
          {current&&reviewable&&!confirmed&&<div className="toolbar">
            <button className="button primary small" disabled={Boolean(reviewBlocked)} onClick={()=>openDialog('review')}>确认本版本</button>
          </div>}
          {confirmed&&current&&onPrior&&<div className="toolbar">
            <button className="button primary small" onClick={onPrior}>进入现有技术对照 <ArrowRight size={15}/></button>
          </div>}
        </>}
        {active&&(!isLayered||selected)&&<section className="layer-advice">
          {!isLayered&&<div className="layer-setup">
            <div className="toolbar layer-reference-tools">
              <MaterialUpload project={project} categories={referenceCategories} label="上传参考专利" disabled={busy} onUploaded={refresh}/>
              {referenceDocuments.length>0&&<button type="button" className="text-button" onClick={()=>showMaterials()}>查看原件与条款</button>}
            </div>
            {referenceDocuments.length>0&&(()=>{
              const readyCount=referenceDocuments.filter(doc=>!documentStatus(doc).busy&&doc.status==='ready').length
              const pendingCount=referenceDocuments.filter(doc=>documentStatus(doc).busy).length
              return <div className="layer-doc-box">
                <div className="layer-doc-summary">
                  <span>参考专利（共 {referenceDocuments.length} 份）</span>
                  <small className="muted">{pendingCount>0
                    ?`已就绪 ${readyCount} / ${referenceDocuments.length} 份，其余 ${pendingCount} 份正按顺序后台识别`
                    :'已全部就绪 · 点击文件名查看提取的正文'}</small>
                </div>
                <ul className="layer-document-status" aria-label="参考专利解析状态">
                  {referenceDocuments.map((doc,index)=>{
                    const info=documentStatus(doc)
                    return <li key={doc.id}>
                      <button type="button" className="layer-doc-row" onClick={()=>showMaterials(doc.id)}>
                        <span className="layer-doc-name"><em className="doc-index">{index+1}.</em> {doc.title||doc.filename}</span>
                        <Badge tone={info.tone}>{info.badge}</Badge>
                      </button>
                    </li>
                  })}
                </ul>
              </div>
            })()}
            <div className="toolbar layer-generate">
              {generateAvailable&&models.length>0&&<select className="layer-model"
                value={model} onChange={event=>setModel(event.target.value)} disabled={busy||upperPending} aria-label="分层生成模型">
                <option value="">自动选择模型</option>
                {[...new Set(models.map(item=>item.vendor))].map(vendor=><optgroup key={vendor} label={vendor}>
                  {models.filter(item=>item.vendor===vendor).map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
                </optgroup>)}
              </select>}
              <button className="button primary small" disabled={!generateAvailable||busy||upperPending||!hasCase} onClick={generateDraft}>
                {busy||upperPending?'正在生成分层稿…':selected?'重新生成分层稿':'生成分层稿'} <ArrowRight size={15}/></button>
            </div>
          </div>}
          {(progress||upperPending)&&<div className="form-strip" role="status">
            <Busy>{progress?progress.phase:(upperJob?.progress||'正在生成分层稿…')}</Busy>
            {progress?<span className="muted">{progress.elapsed} 秒</span>:
              data.ai_queue?.waiting>0&&<span className="muted">当前 AI 通道忙碌（{data.ai_queue.active}/{data.ai_queue.max_concurrency}），已自动排队</span>}
          </div>}
          {!upperPending&&upperJob?.status==='failed'&&upperJob.error&&!error&&
            <p className="alert error" role="alert">{upperJob.error}</p>}
          {!isLayered&&!generateAvailable&&<p className="alert warn" role="status">分层模型当前不可用。请联系工作台管理员检查 WorkBuddy 配置。</p>}
          {generateAvailable&&!hasCase&&<p className="muted">上传参考专利并等解析完成后即可生成。</p>}
          {error&&generateAvailable&&!dialog&&<p className="alert error" role="alert">{error}</p>}
          {confirmed&&current&&onPrior&&!isLayered&&<div className="toolbar">
            <button type="button" className="button secondary small" onClick={onPrior}>进入现有技术对照 <ArrowRight size={15}/></button>
          </div>}
          {latestUpper&&latestCombo&&<div className="chips" role="tablist" aria-label="切换分层草稿类型">
            <button type="button" className={'chip '+(isUpper?'selected':'')} aria-pressed={isUpper}
              onClick={()=>setOpinionTab('upper_layering')}>上位取代基草稿</button>
            <button type="button" className={'chip '+(!isUpper?'selected':'')} aria-pressed={!isUpper}
              onClick={()=>setOpinionTab('layering')}>组合分层建议（待采纳）</button>
          </div>}
          {selected&&<>
            {previewError?<div className="alert error" role="alert">{previewError}
              <button className="text-button" onClick={()=>setRetry(value=>value+1)}>重新核算建议</button></div>:
              !tested?<Busy>正在生成分层稿…</Busy>:isUpper?
                <UpperDraft {...{project,root}} identifier={selected.id} value={tested}
                  onUpdated={next=>setPreview({id:selected.id,value:next})}/>:<>
                <h3>分层稿（待采纳）</h3>
                {selected.source==='program'&&<ProgramDraftNotice explanation={selected.body.fallback}
                  model={modelName(selected.body.fallback?.model)}/>}
                {tested.gaps.length===1&&<p className="alert warn" role="status">{tested.gaps[0]}</p>}
                {tested.gaps.length>1&&<details className="alert warn layer-gap"><summary>{tested.gaps.length} 处待核对</summary>
                  <ul className="layer-findings">{tested.gaps.map(gap=><li key={gap}>{gap}</li>)}</ul></details>}
                {selected.source!=='program'&&!tested.result&&<p className="muted">{selected.body.text}</p>}
                <DraftDetails draft={tested.draft}/>
                <LayerResults key={selected.id} comparison={tested.comparison} result={tested.result} draft={tested.draft}
                  project={project} layerNotes={tested.layer_notes} refs={tested.references}/>
                {reviewable&&<button className="button primary small" disabled={tested.gaps.length>0}
                  onClick={()=>openDialog('apply')}>采纳并保存分层稿</button>}
              </>}
          </>}
        </section>}
      </div>
    </section>
    {active&&<details ref={materials} className="panel layer-details">
        <summary>原件与条款
          {selectedRefs.length>0&&<span>{selectedCase.length} 条案例引用
            {selectedSupport.length>0&&` · 本案依据 ${selectedSupport.length} 条`}</span>}
        </summary>
        <Materials {...{project,data,selectedRefs,setSelectedRefs,run,refresh,openEditor,reviewable}}
          layering automaticCase showUpload={isLayered} focusedDoc={focusDoc}/>
      </details>}
    {isLayered&&!current&&<div className="toolbar">
      {revision&&revision.batch_id===data.batch?.id&&onRestore&&<button type="button" className="button secondary small" onClick={()=>onRestore(revision)}>恢复为此版本</button>}
      <button type="button" className="button secondary small" onClick={onLatest}>返回当前版本</button>
    </div>}
    {isLayered&&<button className="text-button layer-history" onClick={onHistory}>查看版本记录</button>}
    {dialog?.rules&&<RuleEditor initial={dialog.rules} stage={2} firstDraft={false} batchId={revision.batch_id}
      records={data.batch.records} existingRefs={version.references} candidates={[]} {...{data,root,selectedRefs,openEditor,refresh}}
      onClose={()=>setDialog(null)} onSubmit={async rules=>{
        await api(root+'/revisions',{method:'POST',body:{...rules,stage:2,batch_id:revision.batch_id,parent_id:revision.id}})
        setDialog(null);await refresh()
      }}/>}
    {(dialog==='apply'||dialog==='review')&&<Modal title={dialog==='apply'?'采纳并保存分层草稿':'记录人工复核'}
      onClose={()=>{if(!busy)setDialog(null)}}>
      <form className="dialog-form" onSubmit={event=>{
        event.preventDefault()
        const note=new FormData(event.currentTarget).get('note')
        submit(()=>dialog==='apply'?api(root+'/layering/'+selected.id+'/apply',{method:'POST',body:{reason:note}}):
          api(root+'/revisions/'+revision.id+'/review',{method:'POST',body:{note}}))
      }}>
        {dialog==='apply'&&<p>将按已核算的结构差异保存新版本，并记录该建议已采纳。</p>}
        <Field label={dialog==='apply'?'采纳理由':'复核说明（选填）'}><textarea name="note" required={dialog==='apply'} maxLength={1600} rows={4}/></Field>
        {error&&<div className="alert error" role="alert">{error}</div>}
        <button className="button primary" disabled={busy}>{busy?'保存中…':dialog==='apply'?'保存分层草稿':'确认版本'}</button>
      </form>
    </Modal>}
  </div>
}

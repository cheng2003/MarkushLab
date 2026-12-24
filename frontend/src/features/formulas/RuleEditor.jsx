import React, { useEffect, useId, useRef, useState } from 'react'
import { Code2, Pencil, Plus, Trash2 } from 'lucide-react'
import { stageName } from '../../services/api'
import { Badge, Field, Modal, Mol } from '../../components/WorkbenchUi'
import ScopedDecomposition from './ScopedDecomposition'
import { LinkedRCombo, LinkedRGuide, linkedROptions, useLinkedRSites } from '../substituents/linked/LinkedRSites'
import { defaultClaim, uniqueCombos, copy, atomSiteCount, hasVariables } from './ruleModel'

export function RuleEditor({ title, limitsOnly=false, initial, initialGroup, focusMoleculeId, data, stage, firstDraft, root, batchId, records, candidates, selectedRefs, existingRefs, onClose, onSubmit, openEditor, refresh }) {
  const [form,setForm] = useState(() => copy(initial))
  const [advanced,setAdvanced] = useState(false)
  const [raw,setRaw] = useState('')
  const [active,setActive] = useState(() => {
    const index=initial.groups.findIndex(group=>group.name===initialGroup&&(!limitsOnly||hasVariables(group)))
    return index>=0 ? index : stage===1 ? Math.max(0,initial.groups.findIndex(hasVariables)) : 0
  })
  const [error,setError] = useState('')
  const [saving,setSaving] = useState(false)
  const [candidateMessage,setCandidateMessage] = useState('')
  const focusedAssignmentRef = useRef(null)
  const comparableCandidates = candidates.filter(item=>item.alternatives?.length)
  const group = form.groups[active]
  const focusedRecord = focusMoleculeId ? records.find(record=>record.id===focusMoleculeId) : null
  const focusedFragments = focusMoleculeId ? group?.assignments[focusMoleculeId] : null
  const linked = useLinkedRSites(group?.core)
  const sites = linked?.sites && Object.keys(linked.sites).length ? linked.sites : null
  const linkedListId = useId()
  const [anchor,setAnchor] = useState(null)
  const xSites = atomSiteCount(group)
  const coreLabel = xSites?'带 X 位和 R 位映射的骨架 SMILES':group?.core&&!hasVariables(group)?'固定结构 SMILES':'带 R 位映射的骨架 SMILES'
  const groupEntries = form.groups.map((item,index) => ({item,index}))
  const variableGroups = groupEntries.filter(({item})=>hasVariables(item))
  const limitsChanged=limitsOnly&&(!!initial.write_combination_limits!==!!form.write_combination_limits||
    variableGroups.some(({item,index})=>JSON.stringify(item.combinations)!==JSON.stringify(initial.groups[index].combinations)))
  const fixedGroups = groupEntries.filter(({item})=>item.core && !hasVariables(item))
  const incompleteGroups = groupEntries.filter(({item})=>!item.core)
  const update = patch => setForm(old => ({...old, ...patch}))
  const changeGroup = patch => setForm(old => ({...old,groups:old.groups.map((g,i) => i === active ? {...g,...patch} : g)}))
  const changeClaim = (index, patch) => setForm(old => ({...old,claims:old.claims.map((claim,i)=>i===index?{...claim,...patch}:claim)}))
  const allNumbers = records.filter(r=>!r.problems.length).map(r=>r.id)
  const [assignment,setAssignment] = useState('')
  const [newCombo,setNewCombo] = useState('')
  const selectedCase = selectedRefs.filter(item=>item.kind==='case')
  const selectedSupport = selectedRefs.filter(item=>item.kind==='support')
  const knownRefs = new Map([...existingRefs, ...selectedRefs].map(item => [item.id,item]))
  const parts = text => text.split('|').map(item=>item.trim()).filter(Boolean)

  useEffect(()=>{
    if (focusMoleculeId) focusedAssignmentRef.current?.scrollIntoView({block:'center'})
  },[focusMoleculeId])

  function groupButton({index}, label) {
    return <button type="button" key={index} className={'chip '+(active===index?'selected':'')}
      aria-pressed={active===index} onClick={()=>{setActive(index);setAssignment('')}}>{label}</button>
  }

  function applySelection(inputIds, replacements) {
    if (form.claims.some(claim=>claim.groups!=null||Object.keys(claim.combinations??{}).length)) {
      throw new Error('草稿含手工限定的条款范围。请用高级规则编辑同步调整通式、组合及条款引用。')
    }
    const selected = new Set(inputIds)
    let preserved = false
    const remaining = form.groups.flatMap(item=>{
      const entries = Object.entries(item.assignments)
      const unselected = entries.filter(([id])=>!selected.has(id))
      if (unselected.length===entries.length && (entries.length||item.core||item.combinations?.length)) return [item]
      if (item.combinations?.length) preserved = true
      return unselected.length||item.combinations?.length ? [{...item,assignments:Object.fromEntries(unselected)}] : []
    })
    const names = new Set(remaining.map(item=>item.name))
    let index = 1
    const newGroups = replacements.map(item=>{
      while(names.has('新分组通式 '+index)) index++
      return {...item,name:'新分组通式 '+index++}
    })
    update({groups:[...remaining,...newGroups]})
    setActive(remaining.length)
    setAssignment(''); setNewCombo(''); setError('')
    return preserved
  }

  return <Modal title={title||(firstDraft?'核对基础稿':'编辑'+stageName[stage]+'规则')} pending={saving&&'正在核对并保存规则…'} onClose={()=>{if (!saving) onClose()}} wide>
    <form className={'dialog-form editor-form'+(title?' ws-rule-editor':'')} inert={saving?'':undefined} onSubmit={async event => {
      event.preventDefault()
      if (saving||limitsOnly&&!limitsChanged) return
      setError(''); setSaving(true)
      try {
        let payload = form
        if (advanced) {
          const edited = JSON.parse(raw)
          payload = {...form,groups:edited.groups,claims:edited.claims}
        }
        await onSubmit(payload)
      } catch (error) {
        if (error.name!=='AbortError') setError(error instanceof SyntaxError ? 'JSON 格式有误。' : error.message)
      }
      finally { setSaving(false) }
    }}>
      {firstDraft&&!advanced&&<p className="muted">本次草稿包含下列全部通式和固定结构。点击任一项可查看结构和逐个分子设置取代基。保存后按整批输入核算，核算通过后可确认版本。</p>}
      {!limitsOnly&&<>
      <div className="two-col"><Field label="草稿标题"><input value={form.title} onChange={e=>update({title:e.target.value})} required/></Field>
        <Field label="核算口径"><select value={form.scope} onChange={e=>update({scope:e.target.value})}>
          <option value="finite">完整有限枚举</option><option value="open">开放限定 · 部分核算</option></select></Field></div>
      {stage > 1 && <>
        <div className="form-strip"><span>案例证据 <strong>{form.case_evidence_ids.length}</strong> 条</span>
          <span>本案依据 <strong>{form.support_evidence_ids.length}</strong> 条</span>
          <button type="button" className="button secondary small" disabled={!selectedRefs.length} onClick={() => update({
            case_evidence_ids:[...new Set([...form.case_evidence_ids,...selectedCase.map(item=>item.id)])],
            support_evidence_ids:[...new Set([...form.support_evidence_ids,...selectedSupport.map(item=>item.id)])],
          })}>加入材料页选中的证据</button></div>
        <div className="chips">
          {['case_evidence_ids','support_evidence_ids'].flatMap(key => form[key].map((id,index) => {
            const ref = knownRefs.get(id)
            const label=ref?.label||((key==='case_evidence_ids'?'案例':'本案依据')+' '+(index+1))
            return <button className="chip" type="button" key={id} onClick={()=>update({[key]:form[key].filter(item=>item!==id)})}
              aria-label={'移除证据 '+label}>{ref?.title||'历史证据'} · {label}{ref?.page&&' · 第 '+ref.page+' 页'} ×</button>
          }))}
        </div>
        {!form.case_evidence_ids.length && <p className="muted">请在分层页勾选参考案例。</p>}
        <Field label="修改理由与本案支持"><textarea value={form.reason} onChange={e=>update({reason:e.target.value})} required rows={2}/></Field>
      </>}
      {stage === 3 && <fieldset className="checks"><legend>本次指定的现有技术</legend>
        {data.documents.filter(item=>item.kind==='prior'&&item.status==='ready').map(item=><label key={item.id}>
          <input type="checkbox" checked={form.prior_document_ids.includes(item.id)} onChange={e=>update({
            prior_document_ids:e.target.checked?[...form.prior_document_ids,item.id]:form.prior_document_ids.filter(id=>id!==item.id),
          })}/>{item.title}</label>)}
        {!data.documents.some(item=>item.kind==='prior'&&item.status==='ready') && <span className="muted">请在现有技术对照页上传并解析对比 PDF。</span>}
      </fieldset>}
      <div className="form-strip">
        <strong>通式与组合</strong><button type="button" className="button secondary small" onClick={()=>{
          if (advanced) {
            try {const value=JSON.parse(raw); update(value); setAdvanced(false); setActive(0); setError('')}
            catch {setError('请先修正 JSON。')}
          } else { setRaw(JSON.stringify({groups:form.groups,claims:form.claims},null,2)); setAdvanced(true) }
        }}><Code2 size={15}/>{advanced?'表单视图':'高级规则编辑'}</button></div>
      </>}
      {limitsOnly&&<p className="muted">限定适用于整稿，各编号取值不变。</p>}
      {stage===1&&variableGroups.length>0&&<label className="check-inline">
        <input type="checkbox" checked={Boolean(form.write_combination_limits)}
          onChange={event=>update({write_combination_limits:event.target.checked})}/>
        <span>将允许组合作为取代基组合限制写入正文</span>
      </label>}
      {!limitsOnly&&stage===1&&form.write_combination_limits&&
        <small className="muted">使用下方「允许组合」设置。默认采用已观察到的整组取值。</small>}
      {advanced ? <textarea className="code-area" aria-label="规则 JSON" rows={13} value={raw} onChange={e=>setRaw(e.target.value)}/> : <>
        {stage===1&&(!limitsOnly||variableGroups.length>1)&&<section className="draft-groups" aria-label="草稿包含的结构">
          <h3>{variableGroups.some(({item})=>atomSiteCount(item))?'带变量的通式':'带 R 位的通式'} · {variableGroups.length} 套</h3>
          <div className="chips">{variableGroups.map(entry=>groupButton(entry,
            `${entry.item.name} · ${Object.keys(entry.item.assignments).length} 条分配`))}</div>
          {!limitsOnly&&(fixedGroups.length>0 ? <details className="inline-details" open={fixedGroups.some(({index})=>index===active) || undefined}>
            <summary>固定结构 · {fixedGroups.length} 个</summary>
            <div className="chips fixed-group-list">{fixedGroups.map(entry=>{
              const ids = Object.keys(entry.item.assignments)
              return groupButton(entry,ids.length===1 ? `分子 ${ids[0]}` : entry.item.name)
            })}</div>
          </details> : <p className="muted">固定结构 · 0 个</p>)}
        </section>}
        {!limitsOnly&&<>
        <div className="chips">
          {(stage===1?incompleteGroups:groupEntries).map(entry=>groupButton(entry,entry.item.name))}
          <button type="button" className="chip" onClick={()=>{
            update({groups:[...form.groups,{name:'通式 '+(form.groups.length+1),core:'',assignments:{},combinations:null}]})
            setActive(form.groups.length);setAssignment('')
          }}><Plus size={14}/>新增通式</button>
        </div>
        </>}
        {group&&(!limitsOnly||hasVariables(group))&&<div className="group-form">
          {limitsOnly&&<strong>{group.name} · 已分配 {Object.keys(group.assignments).length} 条 · 允许 {group.combinations?.length??uniqueCombos(group).length} 组</strong>}
          {stage===1&&group.core&&<Mol smiles={group.core} xSites={xSites} compact monochrome alt={group.name+'的结构'}
            atoms={anchor?.core===group.core?[anchor.index]:null}/>}
          {!limitsOnly&&<>
          <div className="two-col"><Field label="通式名称"><input value={group.name} onChange={e=>changeGroup({name:e.target.value})} required/></Field>
            <Field label={coreLabel}><div className="input-action"><input aria-label={coreLabel} className="mono" value={group.core} onChange={e=>changeGroup({core:e.target.value})} required placeholder="[*:1]c1ccccc1"/>
              {!xSites&&<button type="button" className="button secondary small" onClick={()=>openEditor(group.core, core=>changeGroup({core}), {formulaInput:stage===1})}><Pencil size={14}/>绘制</button>}</div></Field></div>
          </>}
          {xSites>0&&<p className="muted">{group.atom_choices
            ? '各 X 位按已定义的元素选项填写：'+Object.entries(group.atom_choices).map(([site,values])=>site+'='+values.join('/')).join('，')+'。'
            : '骨架中的 [cH:1] 对应 X1'+(xSites===2?'，[cH:2] 对应 X2':'')+'。每组填写各 X 位的 CH 或 N 取值。'}各 R 位片段用 | 分隔。</p>}
          {linked?.error&&<small className="field-error">{linked.error}</small>}
          {sites&&<LinkedRGuide sites={sites} options={linkedROptions(group)} listId={linkedListId}
            onHighlight={index=>setAnchor({core:group.core,index})}/>}
          {!limitsOnly&&<>
          {focusMoleculeId&&focusedRecord&&focusedFragments&&<section className="focused-molecule-repair" aria-label={'修正分子 '+focusMoleculeId}>
            <strong>当前修正对象 · 分子 {focusMoleculeId} · {group.name}</strong>
            <Mol smiles={focusedRecord.raw||focusedRecord.key} compact monochrome alt={'分子 '+focusMoleculeId+' 原始结构'}/>
            <p>原始 SMILES <code>{focusedRecord.raw||focusedRecord.key}</code></p>
            <p>现有取值</p><div className="chips">{focusedFragments.map((fragment,index)=><code className="chip" key={index}>{fragment}</code>)}</div>
          </section>}
          <details className="inline-details" open={Boolean(sites||(focusMoleculeId&&Object.hasOwn(group.assignments,focusMoleculeId)))||undefined}><summary>逐个分子设置取代基 · {Object.keys(group.assignments).length} 条</summary>
            <div className="assignment-list">
              {Object.entries(group.assignments).map(([id,combo])=><div key={sites?id:JSON.stringify([id,combo])}
                ref={id===focusMoleculeId?focusedAssignmentRef:null}
                className={'assignment'+(sites?' linked-assignment':'')+(id===focusMoleculeId?' focused-assignment':'')}>
                <Badge>{id}</Badge>{id===focusMoleculeId&&<Badge tone="good">当前修正</Badge>}{sites ? <LinkedRCombo combo={combo} sites={sites} listId={linkedListId} label={'分子 '+id}
                  onChange={value=>changeGroup({assignments:{...group.assignments,[id]:value}})}/> :
                  <input aria-label={'分子 '+id+' 的取代基'} defaultValue={combo.join(' | ')} onBlur={e=>changeGroup({assignments:{...group.assignments,[id]:parts(e.target.value)}})}/>}
                <button type="button" className="icon-button" aria-label={'删除分配 '+id} onClick={()=>{
                  const values={...group.assignments}; delete values[id]; changeGroup({assignments:values})
                }}><Trash2 size={16}/></button></div>)}
              <div className="assignment"><select aria-label="新增分子编号" value={assignment} onChange={e=>setAssignment(e.target.value)}>
                <option value="">选编号</option>{allNumbers.filter(id=>!(id in group.assignments)).map(id=><option key={id}>{id}</option>)}</select>
                <button type="button" className="button secondary small" disabled={!assignment} onClick={()=>{
                  changeGroup({assignments:{...group.assignments,[assignment]:[]}});setAssignment('')
                }}>添加分配</button></div>
            </div>
          </details>
          </>}
          <Field label="允许组合"><select value={group.combinations===null?'observed':'custom'} onChange={e=>changeGroup({
            combinations:e.target.value==='observed'?null:uniqueCombos(group),
          })}><option value="observed">保留逐编号出现的组合</option><option value="custom">编辑允许组合</option></select></Field>
          {group.combinations!==null&&<div className="assignment-list">
            {group.combinations.map((combo,index)=><div className={'assignment'+(sites?' linked-assignment':'')} key={index}><Badge>{index+1}</Badge>
              {sites ? <LinkedRCombo combo={combo} sites={sites} listId={linkedListId} label={'允许组合 '+(index+1)} onChange={value=>{
                const values=[...group.combinations];values[index]=value;changeGroup({combinations:values})
              }}/> : <input aria-label={'允许组合 '+(index+1)} value={combo.join(' | ')} onChange={e=>{
                const values=[...group.combinations];values[index]=e.target.value.split('|').map(item=>item.trimStart());changeGroup({combinations:values})
              }} onBlur={e=>{const values=[...group.combinations];values[index]=parts(e.target.value);changeGroup({combinations:values})}}/>}
              <button type="button" className="icon-button" aria-label={'移除组合 '+(index+1)} onClick={()=>changeGroup({combinations:group.combinations.filter((_,i)=>i!==index)})}><Trash2 size={16}/></button>
            </div>)}
            <div className="input-action">{!sites&&<input aria-label="新组合片段" value={newCombo} onChange={e=>setNewCombo(e.target.value)} placeholder="例如：Cl[*:1] | CC[*:2]"/>}
              <button type="button" className="button secondary small" onClick={()=>{changeGroup({combinations:[...group.combinations,sites?[]:parts(newCombo)]});setNewCombo('')}}>添加组合</button></div>
          </div>}
          {!limitsOnly&&form.groups.length>1&&<button type="button" className="text-button danger" onClick={()=>{
            update({groups:form.groups.filter((_,i)=>i!==active)});setActive(0)
          }}>移除此通式</button>}
        </div>}
        {!limitsOnly&&stage===1&&comparableCandidates.length>0&&<details className="inline-details">
          <summary>比较候选通式</summary>
          {comparableCandidates.map(item=><section key={item.id}>
            <p>{item.input_ids.length} 个分子 · {item.input_ids.join('、')}</p>
            {[item,...item.alternatives].sort((a,b)=>(a.assessment?.rank??Infinity)-(b.assessment?.rank??Infinity)).map(option=>{
              const core=option.groups[0].core
              const assessment=option.assessment
              const assigned=form.groups.some(group=>group.core===core&&
                Object.keys(group.assignments).length===item.input_ids.length&&item.input_ids.every(id=>Object.hasOwn(group.assignments,id)))
              return <div className="list-row" key={option.id}>
                <div><strong>{option.id}</strong>
                  {assessment&&<div className="muted">{assessment.status==='unavailable'?'候选核算未完成':<>
                    还原 {assessment.verified}/{assessment.total} · {{
                      verified:'成文核算一致',expanded:'成文有额外结构',partial:'范围核算未完成',needs_correction:'存在待核对项'
                    }[assessment.status]}
                    <br/>{assessment.variables} 个变量 · {assessment.fragments} 种具体取值 · {assessment.mapping_issues} 条分配问题
                    {assessment.boundary_checked!=null&&<><br/>已定位切口 {assessment.boundary_checked}/{assessment.total}
                      {assessment.boundary_checked>0&&` · 切开环键 ${assessment.ring_cuts} 条分子 · 切开常见官能团 ${assessment.functional_cuts} 条分子`}
                    </>}
                  </>}</div>}
                  <Mol smiles={core} compact monochrome alt={`候选 ${option.id}`}/></div>
                <button type="button" className="button secondary small" disabled={assigned} aria-label={'使用候选 '+option.id}
                  onClick={()=>{
                    setCandidateMessage('')
                    try {
                      const preserved=applySelection(item.input_ids,option.groups)
                      setCandidateMessage(preserved?'已采用候选，原自定义组合仍需复核。':'已采用候选，保存后重新核算整批。')
                    } catch (error) {setError(error.message)}
                  }}>{assigned?'当前使用':'采用'}</button>
              </div>
            })}
          </section>)}
          {candidateMessage&&<div role="status" className="alert good">{candidateMessage}</div>}
        </details>}
        {!limitsOnly&&stage===1&&<ScopedDecomposition {...{root,batchId,openEditor,refresh,records}} onApply={applySelection}/>}
        {stage>1 && <div className="claim-edit"><div className="form-strip"><strong>权利要求层级</strong>
          <button type="button" className="button secondary small" onClick={()=>{
            let index = form.claims.length + 1
            while(form.claims.some(claim=>claim.id==='C'+index)) index++
            update({claims:[...form.claims,{...defaultClaim(),id:'C'+index,parent:form.claims[0].id}]})
          }}><Plus size={15}/>新增从属项</button></div>
          {form.claims.map((claim,i)=><div className="claim-form" key={i}>
            <div className="form-strip"><Badge>{claim.id}</Badge><span>{claim.parent?'从属 · '+claim.parent:'独立项'}</span>
              {i>0&&<button className="icon-button" type="button" aria-label={'删除 '+claim.id}
                disabled={form.claims.some(item=>item.parent===claim.id)} onClick={()=>update({claims:form.claims.filter((_,j)=>j!==i)})}><Trash2 size={16}/></button>}</div>
            {claim.parent&&<Field label="引用母项"><select value={claim.parent} onChange={e=>changeClaim(i,{parent:e.target.value})}>
              {form.claims.slice(0,i).map(item=><option key={item.id} value={item.id}>{item.id} {item.title}</option>)}
            </select></Field>}
            <Field label="条款标题"><input value={claim.title} onChange={e=>changeClaim(i,{title:e.target.value})} placeholder={claim.parent?"标题可选，范围由下方条件限定":"可选"}/></Field>
            {claim.parent&&<fieldset className="checks"><legend>限定适用通式</legend>{form.groups.map(g=><label key={g.name}><input type="checkbox"
              checked={claim.groups===null||claim.groups.includes(g.name)} onChange={e=>{
                const current=claim.groups??form.groups.map(g=>g.name)
                const combinations={...claim.combinations}
                if(!e.target.checked) delete combinations[g.name]
                changeClaim(i,{groups:e.target.checked?[...current,g.name]:current.filter(item=>item!==g.name),combinations})
              }}/>{g.name}</label>)}</fieldset>}
            {claim.parent && <button type="button" className="text-button" onClick={()=>changeClaim(i,{combinations:
              Object.fromEntries(form.groups.filter(g=>claim.groups===null||claim.groups.includes(g.name))
                .map(g=>[g.name,Object.values(g.assignments)]))})}>从属项限于已观察组合</button>}
            {Object.keys(claim.combinations||{}).length>0&&<small>已限定为所选通式的组合，保存后核对是否小于母项范围。</small>}
            {form.scope==='open'&&<Field label="人工文字限定"><textarea value={claim.text} onChange={e=>changeClaim(i,{text:e.target.value})} rows={2}/></Field>}
          </div>)}
        </div>}
      </>}
      {error&&<div className="alert error" role="alert">{error}</div>}
      <div className="modal-footer"><button type="button" className="button secondary" onClick={onClose}>取消</button>
        <button className="button primary" disabled={saving||limitsOnly&&!limitsChanged}>{saving?'保存中…':firstDraft?'保存基础稿并核算':'另存新版本并核验'}</button></div>
    </form>
  </Modal>
}

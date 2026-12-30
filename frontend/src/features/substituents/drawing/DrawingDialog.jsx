import { localSelection, useDrawingMatch, useDrawingScratch } from './drawingSession'
import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Pencil } from 'lucide-react'
import { api } from '../../../services/api'
import { Field, Modal, Mol } from '../../../components/WorkbenchUi'
import { DecisionDialog } from '../../revisions/RevisionSave'
import { atomChoices, atomText, groupAtoms } from './drawingInput'
import { simpleFragmentName } from '../../formulas/FormulaSubstituents'
import { GuideContext } from './MatchGuide'
import { DrawingResults } from './DrawingResults'
import { ProbeEnabled, TrialImpact } from './MatchDiagnosis'
import { AttachmentEditor } from '../../structure-editor/AttachmentEditor'
import { choiceSummary } from './choiceSummary'

// A physical cut need not determine which branch (or implicit H) belongs to a site.
// Use the same plan order and one-based fragment atom numbers as the comparison view.
function splitDetail(item,plan) {
  const key=c=>c.bonds.map(b=>b.bond).sort((a,b)=>a-b).join(',')
  const bonds=key(plan)
  const peers=item.cuts.filter(c=>key(c)===bonds)
  if(peers.length===1)return null
  const assigned=plan.segments.map((part,i)=>{
    const label=item.labels[i]
    const name={hydrogen:'氢',single_bond:'单键直连',double_bond:'双键直连',triple_bond:'三键直连'}[part.kind]||
      (part.value&&simpleFragmentName(part.value))||(/^N\[\*:\d+\]$/.test(part.value)?'氨基':'')
    const atoms=part.atoms.length?'片段原子 '+part.atoms.map(n=>n+1).join('、'):''
    return label+' '+(name&&atoms?name+'（'+atoms+'）':name||atoms||'需核对')
  })
  return <><br/>方案 {item.cuts.indexOf(plan)+1} · {assigned.join('，')}</>
}

function FragmentSummary({draft,book}) {
  return [['片段选择',draft.fragment_picks],['重做记录',draft.fragment_redo]].map(([label,entries])=>
    entries?.map(({fragment,cut,ids})=>{
      const item=book?.fragments.find(f=>f.id===fragment)
      const plan=item?.cuts.find(c=>c.id===cut)
      return <p key={label+fragment} data-cut={cut} data-fragment={fragment} style={{overflowWrap:'anywhere'}}>
        <strong>{label} · {ids.length} 条{plan&&' · '+item.labels.join('、')+
          (plan.bonds.length?' · 片段键 '+plan.bonds.map(b=>b.bond+1).join('、'):' · 端点归属')}</strong>
        <br/>编号 {ids.join('、')}
        {plan?splitDetail(item,plan):<span className="v2-warn"><br/>当前预览无法核实这份选择的归属。请先点“返回选择”，保留原暂存并核对后再覆盖。</span>}
      </p>
    }))
}

export function DrawingDialog({root,batchId,expectedHead,records,formulas,openEditor,onSaved,onClose,disabled,autoAdvice,initialFormula,selectedFormula,saveIdea,structureLocks,canvas,actor,resumeActor,mode}) {
  const panel = useRef(null)
  const [editing,setEditing] = useState(false)
  const [confirmRedo,setConfirmRedo] = useState(null)
  const [selecting,setSelecting] = useState(!!selectedFormula?.pickPositions)
  const directPositions = useRef(selecting)
  const [inCanvas,setInCanvas] = useState(false)
  const [needsMatch,setNeedsMatch] = useState(false)
  const [sourceGroup,setSourceGroup] = useState(selectedFormula?.name)
  const [release,setRelease] = useState(null)
  const [busy,setBusy] = useState('')
  const [error,setError] = useState('')
  /** @typedef {{ jobId: string, route: string }} Route */
  const [restoreRoute, setRestoreRoute] = useState(/** @type {Route | null} */ (null))
  const originalRoute = useRef(/** @type {Route | null} */ (null))
  const path = root+'/batches/'+batchId+'/drawing'
  const {core,setCore,atoms,setAtoms,pins,setPins,positions,setPositions,instruction,setInstruction,allowAdvice,setAllowAdvice,
    jobId,cancelMatch,progress,trial,setTrial,previous,original,setOriginal,run,change,resumeId,resume,recover} =
    useDrawingMatch({root,batchId,path,expectedHead,autoAdvice,records,selectedFormula,canvas,setBusy,setError,actor:resumeActor,mode})
  const {scratch,closing,setClosing,overwrite,setOverwrite,stashError,setStashError,saveProgress} =
    useDrawingScratch({path,expectedHead,mode,busy,setBusy,setError,onClose})

  useEffect(()=>{
    // Suppress only the key's native dismissal. Otherwise Edge closes the new
    // confirmation with the same Escape that opened it from the drawing modal.
    function protectConfirmation(event) {
      if (event.key==='Escape' && !document.querySelector('dialog[open]') &&
          (trial ? progress.current : previous)?.dirty) event.preventDefault()
    }
    document.addEventListener('keydown',protectConfirmation)
    return ()=>document.removeEventListener('keydown',protectConfirmation)
  },[trial,previous])

  useLayoutEffect(()=>{
    if (trial) {
      setEditing(false)
      setNeedsMatch(false)
      panel.current?.closest('.modal')?.scrollTo(0,0)
    }
  },[trial?.jobId])

  function cancelPositions() {
    if (!directPositions.current) return setSelecting(false)
    onClose()
    if (typeof selectedFormula?.onCancelPositions === 'function') selectedFormula.onCancelPositions()
  }

  /**
   * @param {string} value
   * @param {object | null} rule
   */
  function applyPositions(value, rule) {
    return rematch(() => {
      directPositions.current = false
      setRestoreRoute(null)
      setCore(value)
      setPositions(rule)
      setSelecting(false)
      setOriginal(null)
      return run(value, false, atoms, pins, false, rule)
    })
  }

  function requestClose() {
    if (selecting) return cancelPositions()
    if (actor&&jobId&&core) {
      cancelMatch()
      setBusy('')
      setNeedsMatch(true)
      return
    }
    if (busy?.stop) busy.stop()
    else if (busy&&!jobId) return
    const current = trial ? progress.current : previous
    if (!current?.dirty) return onClose()
    if (jobId) {
      cancelMatch()
      setBusy('')
    }
    setStashError('')
    setClosing(current)
  }

  // Ask before changing the preview, so cancelling also keeps the pending
  // canvas or attachment form intact. A canvas save awaits this same decision.
  async function rematch(action) {
    const source=trial?progress.current:previous
    if(source?.draft.fragment_redo?.length){
      const accepted=await new Promise(resolve=>setConfirmRedo({resolve}))
      if(!accepted)return false
    }
    await action()
    return true
  }

  function answer(accepted) {
    setConfirmRedo(null)
    confirmRedo.resolve(accepted)
  }

  function draw(sample,direct=false) {
    try {
      const choices = sample ? {} : atomChoices(atoms)||{}
      const sites = Object.keys(choices).length
      if (sites>12 || Object.keys(choices).some((_,index)=>!choices['X'+(index+1)])) {
        throw new Error('请从 X1 开始连续设置原子变量，最多 12 个。')
      }
      const currentGroup = !sample && !trial && !previous &&
        formulas?.find(g=>g.name===sourceGroup&&g.core===core.trim()&&groupAtoms(g)===atoms)
      const blankTitle = expectedHead ? '从空白开始绘制' : '新画通式'
      openEditor(
        sample?.key || core.trim(),
        /**
         * @param {{smiles: string, choices: Record<string, string[]>, pins: object[], lockGroup?: string, positionRule?: object | null}} drawing
         * @param {() => void} checkCanvas
         */
        async ({ smiles, choices, pins: nextPins, lockGroup, positionRule = positions }, checkCanvas) => {
          if (lockGroup) {
            checkCanvas?.()
            const request = {
              method: 'POST',
              body: { expected_head: expectedHead, group: lockGroup, pins: nextPins },
            }
            await onSaved(await api(path + '/locks', request))
            return
          }
          const nextAtoms = atomText(choices)
          const submitted = await rematch(() => {
            checkCanvas?.()
            setRestoreRoute(null)
            return run(smiles, false, nextAtoms, nextPins, true, positionRule)
          })
          // The editor leaves the drawing open on cancellation.
          if (!submitted) throw new DOMException('已取消重新匹配', 'AbortError')
          setPositions(positionRule)
          setOriginal(null)
          setCore(smiles)
          setAtoms(nextAtoms)
          setPins(nextPins)
          setInCanvas(false)
        },
        {
          batchPositions: { path, expectedHead, core, atoms, rule: positions },
          title:
            actor && currentGroup
              ? '编辑当前通式'
              : actor && !sample && !core.trim()
                ? blankTitle
                : '绘制整批通式',
          formulaInput: true,
          formulaXSites: sites || null,
          batchChoices: choices,
          representativeId: sample?.id,
          submitLabel: '预览匹配结果',
          batchPins: pins,
          lockGroup: currentGroup?.name,
          onCanvasCancel: () => {
            setInCanvas(false)
            if (direct) {
              onClose()
              canvas.onCancel?.()
            }
          },
        },
      )
      setInCanvas(true)
    } catch (error) { setError(error.message) }
  }

  // Reuse the same editor, constraints and submission path for direct entry.
  const initialCanvas = useRef(canvas)
  useLayoutEffect(()=>{
    if (!initialCanvas.current) return
    const {sample,match,restore} = initialCanvas.current
    if (restore?.token&&!scratch) return
    initialCanvas.current = null
    if (restore?.job&&restore.job===resumeId) resume()
    else if (restore?.token&&scratch?.token===restore.token&&scratch.draft) recover(scratch.draft)
    else if (restore) setError('上次操作已改变或失效，请重新选择可恢复的进度。')
    else if (match) run()
    else draw(sample,true)
  },[scratch])

  function reuse(group) {
    if (!group) return
    setSourceGroup(group.name)
    setAtoms(groupAtoms(group))
    setPositions(group.attachment?.rule||null)
    change(setCore,group.attachment?.template||group.core)
  }

  const currentJob = /** @type {{ jobId: string } | null} */ (trial)
  const initialRoute = restoreRoute && restoreRoute.jobId === currentJob?.jobId ? restoreRoute.route : null
  /**
   * @param {string} value
   * @param {boolean} [probe]
   * @param {Record<string, string[]> | null} [choices]
   * @param {string | null} [fromRoute]
   */
  function retryCore(value, probe = false, choices = null, fromRoute = null) {
    return rematch(async () => {
      setRestoreRoute(null)
      change(setCore, value)
      const nextAtoms = choices ? atomText(choices) : atoms
      if (probe) {
        originalRoute.current = currentJob && fromRoute ? { jobId: currentJob.jobId, route: fromRoute } : null
        rememberOriginal()
        setAtoms(nextAtoms)
        setAllowAdvice(false)
      }
      const nextJobId = await run(value, probe, nextAtoms)
      if (nextJobId && fromRoute) setRestoreRoute({ jobId: nextJobId, route: fromRoute })
    })
  }

  function rememberOriginal() {
    if (trial) {
      setOriginal({core,atoms,trial:trial?.advice?.pending?{...trial,advice:null}:trial})
    }
  }

  // A direct canvas has no underlay. During a re-edit keep the unsubmitted
  // selections mounted, but relinquish the dialog and its keyboard handlers.
  const prompt = confirmRedo&&<DecisionDialog title="重新匹配并放弃旧重做记录？" onBack={()=>answer(false)}>
      <p>新预览不能沿用原片段重做记录时，将清除这些记录。可先返回并暂存原选择。</p>
      <div className="modal-footer">
        <button type="button" className="button secondary" data-initial-focus onClick={()=>answer(false)}>返回设置</button>
        <button type="button" className="button primary" onClick={()=>answer(true)}>确认重新匹配</button>
      </div>
    </DecisionDialog>
  if (inCanvas&&!trial) return prompt
  const waiting=!!busy&&!trial&&!closing&&!overwrite&&!release
  const canContinue=initialFormula&&!core&&!trial
  const title=waiting?'匹配通式':actor&&trial?'匹配结果预览':'自定义通式并批量提取取代基'
  return <><Modal wide={!waiting} suspended={inCanvas} title={title} onClose={requestClose} pending={!closing&&!overwrite&&busy}>
    {waiting&&<div className="drawing-wait">
      <span>预览期间，当前稿不会改变。</span>
      {actor&&jobId&&core&&<button type="button" className="button secondary small" onClick={requestClose}>停止等待并保留通式</button>}
    </div>}
    <fieldset ref={panel} className="batch-drawing" hidden={waiting} disabled={!!busy||disabled}>
          {selecting && (
            <AttachmentEditor
              {...{ core, atoms, path, expectedHead }}
              rule={positions}
              cancel={cancelPositions}
              apply={applyPositions}
            />
          )}
      <div hidden={selecting} style={selecting?undefined:{display:'contents'}}>
      {trial&&<div className="drawing-edit-bar">
        <span>{expectedHead?'基于当前稿 · ':''}{records.length} 条输入 · 匹配预览，尚未保存</span>
        {saveIdea&&<details><summary>更多操作</summary>{saveIdea(trial.jobId,expectedHead)}</details>}
        {actor&&<button type="button" className="text-button" onClick={()=>draw()}>回画布修改</button>}
        <button type="button" className="text-button" onClick={()=>setSelecting(true)}>{positions?'修改可变连接位点':'设置可变连接位点'}</button>
        <button type="button" className="text-button" aria-expanded={editing} onClick={()=>setEditing(!editing)}>
          <Pencil size={14}/>{editing?'收起拆分设置':'拆分设置'}
        </button>
      </div>}
      <div className="drawing-inputs" hidden={!!trial&&!editing} onChange={()=>setNeedsMatch(true)}>
      {actor&&needsMatch&&!busy&&!trial&&<p role="status">请重新预览，当前稿未改变。</p>}
      {resumeActor&&!actor&&<strong>{mode==='auto'?'全自动生成':mode==='representative'?'从代表分子开始':'我已有通式'}</strong>}
      {!!structureLocks?.length&&<details className="drawing-pins">
        <summary>已锁定 {structureLocks.length} 处骨架</summary>
        <p>修改时须保留高亮选区。解除后可在新版本中调整，不会修改原稿。</p>
        {structureLocks.map(({id,reference:pin,ids},index)=><div key={id}>
          <Mol smiles={pin.core} xSites={pin.x_sites} atoms={pin.atoms} compact alt={'骨架锁 '+(index+1)}/>
          <span>骨架锁 {index+1} · {ids.length} 条分子</span>
          {!trial&&!previous&&<button type="button" className="text-button" onClick={()=>setRelease({id,index})}>
            解除骨架锁 {index+1}
          </button>}
        </div>)}
        {(trial||previous)&&<p>请先完成或退出本次预览，再重新打开后解除。</p>}
      </details>}
      {!!pins.length&&<details className="drawing-pins">
        <summary>本次预览保留 {pins.length} 处选区</summary>
        {pins.map((pin,index)=><div key={index}>
          <Mol smiles={pin.core} xSites={pin.x_sites} atoms={pin.atoms} compact alt={'待固定的骨架 '+(index+1)}/>
          <button type="button" className="text-button" onClick={()=>change(setPins,pins.filter((_,i)=>i!==index))}>
            取消选区 {index+1} 的锁定
          </button>
        </div>)}
      </details>}
      {canContinue&&<button type="button" className="button secondary small"
        onClick={()=>reuse(initialFormula)}>继续核对 {initialFormula.name}</button>}
      {formulas?.length===1&&(!canContinue||initialFormula.name!==formulas[0].name)&&
        <button type="button" className="button secondary small" onClick={()=>reuse(formulas[0])}>载入 {formulas[0].name}</button>}
      {formulas?.length>1&&<Field label="选择已有通式"><select value="" onChange={e=>reuse(formulas[Number(e.target.value)])}>
        <option disabled value="">从当前稿载入</option>
        {formulas.map((group,i)=><option key={group.name} value={i}>{group.name}</option>)}
      </select></Field>}
      {scratch?.unavailable&&<p role="status">暂存服务不可用，可以继续预览和保存前检查。</p>}
      {scratch?.draft&&!trial&&!core&&!busy&&<div>
        <button type="button" className="button secondary small" onClick={()=>rematch(()=>recover(scratch.draft))}>恢复暂存的选择</button>
        <p>暂存{choiceSummary(scratch.draft)}。仅恢复当前账号在本稿暂存的偏好和选择，不会发送模型请求。</p>
      </div>}
      {resumeId&&!trial&&!core&&!busy&&<div>
        <button type="button" className="button secondary small" onClick={()=>rematch(resume)}>恢复上次通式和候选</button>
        <p>恢复本标签页上次提交的图和本机候选。未保存的偏好、勾选和模型请求不会重放。</p>
      </div>}
      <div className="drawing-input">
        <Field label="整批通式 SMILES">
          <input className="mono" maxLength={4000} autoFocus value={core}
            placeholder="支持 [*:1]、R1 或 *，也可以在画布中绘制"
            onChange={e=>change(setCore,e.target.value)}/>
        </Field>
        {(!actor||!trial)&&<button type="button" className="button secondary" onClick={()=>draw()}><Pencil size={15}/>绘制通式</button>}
        {!trial&&core.trim()&&<button type="button" className="button secondary" onClick={()=>setSelecting(true)}>
          {positions?'修改可变连接位点':'设置可变连接位点'}</button>}
        <button type="button" className="button primary" disabled={!core.trim()} title={!core.trim()?'请先填写通式或在画布中绘制':undefined} onClick={()=>rematch(()=>run(core,!!original))}>预览匹配结果</button>
      </div>
      {trial&&!!progress.current?.draft.fragment_redo?.length&&<p role="status">
        修改设置后，可撤销修改并恢复选择。重新匹配前请先暂存，放弃原预览将清除片段重做记录。
      </p>}
      <details className="drawing-preference" open={editing||!!instruction||allowAdvice}>
        <summary>设置拆分要求{instruction.trim()?' · 已填写':''}{allowAdvice&&!positions&&autoAdvice?' · 本次已允许发送给 WorkBuddy':''}</summary>
        <Field label="拆分要求（选填）">
          <input value={instruction} maxLength={300} placeholder="例如 R1 为亚甲基，R2 为单键直连"
            onChange={e=>change(setInstruction,e.target.value)}/>
        </Field>
        {positions&&<small>可变连接位点只在本机匹配，请核对各个候选位置。</small>}
        {autoAdvice&&!positions&&<label className="check-inline">
          <input type="checkbox" checked={allowAdvice} onChange={e=>change(setAllowAdvice,e.target.checked)}/>
          <span>本机无法判定时允许 WorkBuddy 协助，仅限本次预览。
            <small>会发送你填写的要求原文、匿名切口特征和拆分示例统计，不自动发送结构式。请勿填写机密信息。</small>
          </span>
        </label>}
      </details>
      <details className="drawing-atoms">
        <summary>原子变量 X（选填）</summary>
          <p>在画布选中原子即可设置 X 位。也可在通式中用 [cH:1] 标记 X1，手动填写取值。多位用分号分隔，如 X1=CH/N；X2=O/S。</p>
        <Field label="X 位取值">
          <input className="mono" maxLength={250} value={atoms} placeholder="X1=CH/N；X2=O/S"
            onChange={e=>change(setAtoms,e.target.value)}/>
        </Field>
      </details>
      </div>
      {previous&&!busy&&!trial&&<div className="drawing-review" role="status">
        修改前的选择仅在本窗口保留。{choiceSummary(previous.draft)}。
        <button type="button" className="text-button" onClick={()=>recover(localSelection(previous))}>撤销修改并恢复选择</button>
      </div>}
      {original&&<div>
        <button type="button" className="button secondary small" onClick={()=>rematch(()=>{
                      setRestoreRoute(originalRoute.current)
          change(setCore,original.core)
          setAtoms(original.atoms)
          setTrial(original.trial)
        })}>
                  返回原通式
                </button>{' '}
                本机试算尚未保存，返回将放弃本次试算中的选择。
                {trial && <TrialImpact original={original} trial={trial} />}
      </div>}
      {!trial&&error&&<div role="alert" className="alert error">{error}</div>}
            <ProbeEnabled.Provider
              value={!needsMatch && !original && !positions && !pins.length && !structureLocks?.length}
            >
              <GuideContext.Provider value={{ enabled: mode === 'provided' && !editing, initialRoute }}>
      {trial&&<DrawingResults key={trial.jobId} root={root} previous={previous} onEdit={actor?()=>draw():undefined} progress={progress} scratch={scratch?.unavailable?null:scratch} saveProgress={saveProgress} retryCore={retryCore}
        retryNetwork={!needsMatch ? strategy=>rematch(()=>run(core,true,atoms,pins,false,null,strategy)) : null}
        {...{trial,records,path,expectedHead,onSaved,busy,setBusy,error,setError,actor,formulas}}/>}
              </GuideContext.Provider>
            </ProbeEnabled.Provider>
      </div>
    </fieldset>
    {closing&&<DecisionDialog title="还有未暂存的选择" className="drawing-exit" busy={!!busy} pending={busy} onBack={()=>setClosing(null)}>
      <p>{!trial&&'修改前的预览中，'}{choiceSummary(closing.draft)}。</p>
      <p>暂存保留预览时的偏好、选区和选择，不生成版本。锁定设置、AI 授权和未预览的修改不会保留。</p>
      {scratch?.unavailable&&<p role="alert">暂存服务不可用。可以继续核对并另存新版本。</p>}
      {!!stashError&&<p role="alert" className="field-error">{stashError} 本次选择仍在窗口中。</p>}
      <div className="modal-footer">
        <button type="button" className="text-button" disabled={!!busy} onClick={onClose}>放弃选择</button>
        <button type="button" className="button secondary" data-initial-focus disabled={!!busy} onClick={()=>setClosing(null)}>继续核对</button>
        <button type="button" className="button primary" disabled={!!busy||!scratch||scratch.unavailable}
          onClick={()=>saveProgress(closing)}>{busy?'正在暂存…':trial?'暂存并退出':'暂存修改前的选择并关闭'}</button>
      </div>
    </DecisionDialog>}
    {release&&<DecisionDialog title="解除骨架锁" busy={!!busy} pending={busy} onBack={()=>setRelease(null)}>
      <p>将解除骨架锁 {release.index+1} 并另存版本。其他骨架锁和已确认的分子拆分结果保持不变，当前未提交的图和偏好不会写入。</p>
      <div className="modal-footer">
        <button type="button" className="button secondary" data-initial-focus disabled={!!busy} onClick={()=>setRelease(null)}>返回</button>
        <button type="button" className="button primary" disabled={!!busy} onClick={async()=>{
          setBusy('正在保存新版本…')
          try {
            const result=await api(path+'/locks',{method:'POST',body:{expected_head:expectedHead,release:release.id}})
            await onSaved(result)
          } catch (e) { setError(e.message);setRelease(null) }
          finally { setBusy('') }
        }}>确认解除并另存</button>
      </div>
    </DecisionDialog>}
    {overwrite&&<DecisionDialog title="覆盖已有暂存？" className="drawing-exit" busy={!!busy} pending={busy} onBack={()=>setOverwrite(null)}>
      <p>原暂存包含{choiceSummary(scratch.draft)}。</p>
      <FragmentSummary draft={scratch.draft} book={scratch.draft.job_id===overwrite.draft.job_id?overwrite.book:null}/>
      <p>本次将暂存{choiceSummary(overwrite.draft)}。</p>
      <FragmentSummary draft={overwrite.draft} book={overwrite.book}/>
      {scratch.draft.job_id!==overwrite.draft.job_id&&<p>两次预览的任务不同。</p>}
      {scratch.draft.instruction!==overwrite.draft.instruction&&<p>拆分偏好已改变。</p>}
      <p>每份基础稿只保留你的一份暂存。覆盖后无法恢复原暂存，草稿版本不变。</p>
      <div className="modal-footer">
        <button type="button" className="button secondary" data-initial-focus onClick={()=>setOverwrite(null)}>返回选择</button>
        <button type="button" className="button primary" onClick={()=>saveProgress(overwrite,true)}>确认覆盖并关闭</button>
      </div>
    </DecisionDialog>}
  </Modal>{prompt}</>
}

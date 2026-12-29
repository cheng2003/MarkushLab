import React, { useEffect, useId, useRef, useState } from 'react'
import { fromFragmentDeletion } from 'ketcher-core'
import { Editor } from 'ketcher-react'
import { StandaloneStructServiceProvider } from 'ketcher-standalone'
import { Focus, ImageIcon, ScanLine, Type } from 'lucide-react'
import 'ketcher-react/dist/index.css'
import { Field, Modal, Mol } from '../../components/WorkbenchUi'
import { api, discardTicket } from '../../services/api'
import {VariableConflicts} from '../formulas/VariableConflicts'
import FragmentSplitPreview from './FragmentSplitPreview'
import FragmentTree from './FragmentTree'
import { prepareAI, usePreviewRequest } from '../../services/aiPreview'
import { DecisionDialog, planBlocked, usePreviewTicket } from '../revisions/RevisionSave'
import { AtomChoices, SelectionTools, selectedSites, selectionKey } from './CanvasSelection'
import { CHEMDRAW_CANVAS_SETTINGS, installKetcherLocalization, KETCHER_SIMPLIFIED_BUTTONS } from './ketcherConfig'
import VariableFields from './VariableFields'
import { useCanvasAliases } from './useCanvasAliases'
import { useScaffoldSites } from './useScaffoldSites'
import { useCanvasSelection } from './useCanvasSelection'
import { useCanvasDraft } from './useCanvasDraft'
import { useCanvasLoader } from './useCanvasLoader'
import { drawingBody, isScaffoldXAtom, showScaffoldXLabels, formatAtomLabels, exportMolfileWithAliases, showFragmentAttachments } from './ketcherCanvas'
import { useFragmentSplit } from './useFragmentSplit'
import { CoreDecision } from '../formulas/CoreDecision'
import { AttachmentEditor } from './AttachmentEditor'
import { atomText } from '../substituents/drawing/drawingInput'

const provider = new StandaloneStructServiceProvider()

/** @typedef {{path:string, expectedHead:string|null, core:string, atoms:string, rule:object|null}} CanvasPositions */
export default function StructureEditor({ value, previewCore, retrySavedCore, onSave, onClose, title = 'Ketcher 结构编辑',
                                          hint, submitLabel = '使用此结构', direct = false, cdxmlUrl,
                                          formulaXSites: initialXSites = null, batchChoices, representativeId,
  batchPositions = /** @type {CanvasPositions | null} */ (null),
                                          batchPins = [], lockGroup = null, lockChoices,
                                          fragmentSites = null, fragmentConnectionNote, splitConfig = null,
                                          outputMolfile = false, formulaInput = false, initialMode = 'replace', canvasDraft }) {
  const instance = useRef(null)
  const shellRef = useRef(null)
  const canvasVersion = useRef(0)
  const initialDrawing = useRef(null)
  const customPortsRef = useRef(new Map())
  const scaffoldXCleanupRef = useRef(null)
  const isBatch = batchChoices !== undefined
  const [cleared,setCleared]=useState(null)
  const [pins, setPins] = useState(batchPins)
  const [positionDraft, setPositionDraft] = useState(
    /** @type {{version:number, core:string, atoms:string}|null} */ (null),
  )
  const [confirmExit,setConfirmExit] = useState(false)
  const [selection, setSelection] = useState(null)
  const [restore, setRestore] = useState(null)
  const [selecting, setSelecting] = useState('')
  const [ready, setReady] = useState(false)
  const [saving, setSaving] = useState(false)
  const [corePlan, setCorePlan] = useState(null)
  usePreviewTicket(corePlan?.preview_id)
  const [error, setError] = useState('')
  const [smilesInput, setSmilesInput] = useState(value || '')
  const [mode, setMode] = useState(initialMode === 'split' && splitConfig ? 'split' : 'replace')
  const [displayMode, setDisplayMode] = useState(splitConfig?.nested?'paired':'independent')
  const [tree, setTree] = useState(null)
  usePreviewTicket(tree?.preview_id)
  const [matching, setMatching] = useState(false)
  const [imagePending, setImagePending] = useState('')
  const recognize = usePreviewRequest(setImagePending,setError)
  const previewing = matching || Boolean(imagePending || selecting)
  const [customVarNotice, setCustomVarNotice] = useState('')
  const [formulaImage, setFormulaImage] = useState(null)
  const [imagePreview, setImagePreview] = useState('')
  const [imageResult, setImageResult] = useState(null)
  const [toolHint, setToolHint] = useState(null)
  const { choices, formulaXSites, xCountRef, removedX, applyScaffoldX, removeLastX, restoreXChoices } =
    useScaffoldSites({ instance, batchChoices, initialXSites, canvasVersion, setError, setCustomVarNotice })
  const isFormula = formulaInput || formulaXSites !== null
  const canChoose = isBatch || Boolean(previewCore)
  const canRecognize = isFormula && document.documentElement.dataset.localOnly!=='true'
  const isFragment = fragmentSites !== null
  const [drawingPanel, setDrawingPanel] = useState(isFragment ? 'reference' : isFormula ? 'variables' : hint ? 'reference' : null)
  const panelId = useId()
  const panelRef = useRef(null)
  const useMolfile = isFormula || isFragment || outputMolfile
  const { checkCanvas, setMolecule, applyingImage } = useCanvasLoader({
    instance, shellRef, canvasVersion, customPortsRef, useMolfile, formulaXSites, isFragment,
  })
  const { nameReview, setNameReview, splitPreview, setSplitPreview, checkSplit, resolveNames } =
    useFragmentSplit(splitConfig, displayMode, checkCanvas)
  const canSplit = Boolean(splitConfig && isFragment && fragmentSites.length === 1)
  const splitSite = canSplit ? fragmentSites[0] : null
  const allowCustomVar = isFormula || (canSplit && mode === 'split')
  const backToCanvas = () => { setCorePlan(null); setError('') }
  const closeDisabled = Boolean(saving || matching || selecting || applyingImage)
  const close = () => {
    if (closeDisabled) return
    if (imagePending) imagePending.stop()
    if (tree) { setTree(null); return }
    if (hasUnsavedDrawing()) {
      setConfirmExit(true)
      return
    }
    corePlan ? backToCanvas() : onClose()
  }

  useEffect(() => {
    const shell = shellRef.current
    if (!shell) return
    const stopWheelChaining = event => {
      let node = event.target instanceof Element ? event.target : null
      while (node && node !== shell) {
        const style = window.getComputedStyle(node)
        const scrollable = (style.overflowY === 'auto' || style.overflowY === 'scroll')
          && node.scrollHeight > node.clientHeight + 1
        if (scrollable) {
          const atTop = node.scrollTop <= 0 && event.deltaY < 0
          const atBottom = node.scrollTop + node.clientHeight >= node.scrollHeight - 1 && event.deltaY > 0
          if (!atTop && !atBottom) {
            event.stopPropagation()
            return
          }
        }
        node = node.parentElement
      }
      event.preventDefault()
      event.stopPropagation()
    }
    shell.addEventListener('wheel', stopWheelChaining, { passive: false })
    return () => shell.removeEventListener('wheel', stopWheelChaining)
  }, [])

  const { siteAction, removeTerminalR } = useCanvasSelection({
    instance, ready, canChoose, formulaXSites, customPortsRef, setCustomVarNotice,
  })

  useEffect(() => installKetcherLocalization(shellRef.current, setToolHint), [ready])

  useEffect(() => {
    if (!formulaImage) {
      setImagePreview('')
      return
    }
    const url = URL.createObjectURL(formulaImage)
    setImagePreview(url)
    return () => URL.revokeObjectURL(url)
  }, [formulaImage])

  useEffect(()=>{
    if (!ready||!isFragment||!instance.current) return
    // Only original return bonds are waves. Keep new labels readable before review.
    return showFragmentAttachments(instance.current.editor.render,fragmentSites)
  },[ready,isFragment,fragmentSites])

  useEffect(() => {
    const ketcher = instance.current
    if (!ready || !ketcher) return
    const clearPreview = action => {
      setNameReview(null)
      setCleared(null)
      canvasVersion.current++
      restoreXChoices(action)
      setTree(null)
      setSelection(null)
      setRestore(null)
      setCustomVarNotice('')
      setSplitPreview(null)
      setCorePlan(null)
    }
    ketcher.changeEvent.add(clearPreview)
    return () => ketcher.changeEvent.remove(clearPreview)
  }, [ready])

  // Register after preview invalidation so the draft sees the new canvas version.
  const { draftStatus, hasUnsavedDrawing } = useCanvasDraft({
    instance, ready, canvasDraft, isBatch, choices, pins, initialDrawing, canvasVersion, customPortsRef,
  })

  useEffect(() => () => {
    scaffoldXCleanupRef.current?.()
    scaffoldXCleanupRef.current = null
  }, [])

  useEffect(() => {
    const ketcher = instance.current
    if (!ready || !formulaXSites || !ketcher) return

    function keepXLabels(action) {
      const operations = action?.operations || []
      const relabelled = new Set(operations.filter(op => op.data?.attribute === 'label').map(op => op.data.aid))
      const ctab = ketcher.editor.render.ctab
      const atoms = ketcher.editor.struct().atoms
      let restored = false
      for (const {data, data2} of operations) {
        if (data?.attribute !== 'aam' || data2?.value !== 0 || !relabelled.has(data.aid)) continue
        const number = data.value
        const atom = atoms.get(data.aid)
        if (!atom || atom.aam || !(number > 0 && number <= formulaXSites)) continue
        // Change events supply the undo action. Preserve the X number in the atom and its redo operation.
        atom.aam = number
        data2.value = number
        ctab.markAtom(data.aid, 1)
        atom.neighbors.forEach(hbid => {
          const hb = ctab.molecule.halfBonds.get(hbid)
          if (hb) ctab.markBond(hb.bid, 1)
        })
        restored = true
      }
      if (restored) ketcher.editor.render.update()
    }

    ketcher.changeEvent.add(keepXLabels)
    return () => ketcher.changeEvent.remove(keepXLabels)
  }, [ready, formulaXSites])

  async function previewSelection({cutBond=false,label,merge=false,pin=false}={}) {
    if (!canChoose || !ready || saving || previewing || selection) return
    if (merge && !isBatch) return
    const version = canvasVersion.current
    setSelecting('本机正在核对选区和原结构…')
    setError(''); setCustomVarNotice('')
    try {
      if (merge && !(instance.current.editor.selection()?.atoms?.length>=3)) {
        throw new Error('请一起框选至少两个编号 R 位和它们相连的骨架原子。')
      }
      const key = selectionKey(instance.current.editor)
      const verifySelection = () => {
        checkCanvas(version)
        if (key!==selectionKey(instance.current.editor)) throw new Error('选区已变化，请重新选择。')
      }
      const molfile = await exportMolfileWithAliases(instance.current,customPortsRef.current)
      verifySelection()
      const body = selectedSites(instance.current.editor,molfile,cutBond)
      if (label) body.label = label
      if (merge) body.merge = true
      if (pin) {
        if (pins.length>=16) throw new Error('单次最多选择 16 处。可以一起框选相邻位置。')
        body.pin = true
        body.atom_choices = choices || lockChoices || Object.fromEntries(
          Array.from({length:formulaXSites||0},(_,i)=>['X'+(i+1),['CH','N']]))
      }
      if (representativeId && initialDrawing.current && drawingBody(instance.current)===initialDrawing.current) {
        body.reference = value
      }
      const result = await api('/structure/selection',{method:'POST',body})
      verifySelection()
      if (pin) {
        if (pins.some(p=>JSON.stringify(p)===JSON.stringify(result.pin))) throw new Error('本次已选中这一处。')
        setPins([...pins,result.pin])
      } else setSelection({...result,label,version,key})
      if (panelRef.current) panelRef.current.scrollTop = 0
    } catch (error) {
      if (error.name!=='AbortError') setError(error.message || '选区无法使用，请重新选择。')
    } finally { setSelecting('') }
  }

  async function loadSelection(option) {
    const source = option ? selection : restore
    if (!source || !ready || saving || previewing) return
    const editor = instance.current.editor
    if (option && source.key!==selectionKey(editor)) {
      setSelection(null)
      setError('选区已变动，请按当前选区重新预览。')
      return
    }
    const before = editor.struct()
    const beforePorts = new Map(customPortsRef.current)
    const smiles = option ? option.core : source.original
    let loadedVersion
    setSelecting('本机正在核对画布连接与立体信息…')
    setError(''); setCustomVarNotice('')
    try {
      checkCanvas(source.version)
      await setMolecule(smiles,source.version)
      loadedVersion = canvasVersion.current
      const molfile = await exportMolfileWithAliases(instance.current,customPortsRef.current)
      const result = await api('/structure/molfile-to-smiles',{method:'POST',body:{molfile,formula:true}})
      checkCanvas(loadedVersion)
      if (result.smiles!==smiles) {
        throw new Error('载入后的结构或立体信息不一致，请核对原图并改用其他切口。')
      }
      setSelection(null)
      setRestore(option ? {original:source.original,version:loadedVersion} : null)
      setCustomVarNotice(option ? '已载入选区方案，点击「'+submitLabel+'」重新核对。' : '已还原上次选区操作')
    } catch (error) {
      if (error.name==='AbortError') return
      // A failed conversion or follow-up request must not strand a replacement
      // on the canvas. Roll back locally without needing another server call.
      if (editor===instance.current?.editor && editor.struct()!==before &&
          (loadedVersion===undefined || loadedVersion===canvasVersion.current)) {
        editor.struct(before,true)
        customPortsRef.current = beforePorts
        setSelection(null)
        if (!option) setRestore({...source,version:canvasVersion.current})
      }
      setError(error.message || '画布载入失败，请检查原结构。')
    } finally { setSelecting('') }
  }

  const aliases = useCanvasAliases({
    instance, customPortsRef, isFormula, formulaXSites, isBatch, canChoose,
    splitSite: mode === 'split' && canSplit ? splitSite : null,
    applyScaffoldX, previewSelection, setError, setCustomVarNotice,
  })

  // usePreviewTicket owns displayed plans. A rejected response never reaches it.
  function checkPreview(plan, version, position) {
    try {
      checkCanvas(version)
      if (position && (!plan.preview_id || plan.preview_id===position.previous || !plan.strict ||
          (plan.strict.selected_position??null)!==position.strategy)) {
        throw new Error('未能核对所选拆分方式，请重新预览。')
      }
    } catch (error) {
      discardTicket(plan?.preview_id)
      throw error
    }
  }

  async function retrySaved() {
    if (!ready || saving || previewing) return
    const version=canvasVersion.current
    setSaving(true);setError('')
    try {
      const plan=await retrySavedCore()
      checkPreview(plan,version)
      setCorePlan({...plan,canvasVersion:version})
    }
    catch (err) { setError(err.message || '未能重算已保存的通式。') }
    finally { setSaving(false) }
  }

  async function choosePosition(strategy) {
    if (saving || !corePlan?.replacement) return
    const {replacement,canvasVersion:version} = corePlan
    setSaving(true); setError('')
    try {
      checkCanvas(version)
      const plan = await previewCore(replacement,strategy)
      checkPreview(plan,version,{previous:corePlan.preview_id,strategy})
      setCorePlan({...plan,replacement,canvasVersion:version})
    } catch (error) {
      setCorePlan(null)
      setError(error.message || '所选拆分方式预览失败，请重新核对。')
    } finally { setSaving(false) }
  }

  async function approveCore(choice,allowExternal) {
    if (saving || !corePlan?.[choice] || corePlan[choice].unchanged || planBlocked(corePlan[choice])) return
    setSaving(true); setError('')
    try {
      checkCanvas(corePlan.canvasVersion)
      await onSave({ preview_id:corePlan.preview_id, choice, confirmed:true, ...(allowExternal?{allow_external:true}:{}) })
    } catch (error) {
      if (error.status===409 || corePlan.canvasVersion!==canvasVersion.current) setCorePlan(null)
      setError(error.message || '未能保存，请返回画布重新核对。')
    }
    finally { setSaving(false) }
  }

  function cancelPositions() {
    setError('')
    setPositionDraft(null)
  }

  /**
   * @param {string} smiles
   * @param {object | null} positionRule
   */
  async function applyPositions(smiles, positionRule) {
    if (saving || !positionDraft) return
    setSaving(true)
    setError('')
    try {
      const check = () => checkCanvas(positionDraft.version)
      check()
      await onSave({ smiles, choices, pins, positionRule }, check)
    } catch (err) {
      if (!(err instanceof Error && err.name === 'AbortError')) {
        setError(err instanceof Error ? err.message : '请返回画布重新核对。')
      }
    } finally {
      setSaving(false)
    }
  }

  async function save(pickPositions=false) {
    if (!ready || saving || previewing || corePlan || selection) return
    if (!isBatch && pins.length) {
      setError('请先点「固定选中骨架并另存版本」，或取消待锁定的选区。如需同时修改结构和锁定，请使用「自定义通式并批量提取取代基」。')
      return
    }
    const version=canvasVersion.current
    setSaving(true); setError('')
    let submittedDrawing
    try {
      aliases.checkDrawingNames()
      if(isFragment)submittedDrawing=drawingBody(instance.current)
      const structure = useMolfile
        ? await exportMolfileWithAliases(instance.current, customPortsRef.current)
        : await instance.current.getSmiles()
      checkCanvas(version)
      if (!structure) { setError('请先绘制结构。'); return }
      if (mode === 'split' && canSplit) {
        if (await checkSplit(structure, version, { apply: true })) onClose()
      } else if (previewCore) {
        const plan = await previewCore(structure)
        checkPreview(plan,version)
        if (plan.strict.can_request_chain || plan.strict.requires_confirmation || planBlocked(plan.strict) || plan.alternative ||
            plan.include_unassigned || plan.strict.position_choices?.length) {
          setCorePlan({...plan,replacement:structure,canvasVersion:version})
        }
        else await onSave({ preview_id:plan.preview_id, choice:'strict' })
      } else {
        const result = formulaInput ? await api('/structure/molfile-to-smiles', {
          method:'POST', body:{molfile:structure, formula:true},
        }) : null
        checkCanvas(version)
        if (isBatch) {
          const markers = []
          instance.current.editor.struct().atoms.forEach(atom=>{
            if (isScaffoldXAtom(atom,1000)) markers.push(atom.aam)
          })
          if (markers.length!==formulaXSites || markers.sort((a,b)=>a-b).some((n,i)=>n!==i+1)) {
            throw new Error('画布的 X 位和取值数量不一致。请重新标记缺少的 X 位，或移除多余的取值。')
          }
        }
        // Keep the actual Ketcher instance, undo stack and unsaved labels until the user applies the sites.
        if (isBatch && batchPositions) {
          const atoms = atomText(choices)
          const changed = result.smiles !== batchPositions.core || atoms !== batchPositions.atoms
          if (pickPositions === true || (batchPositions.rule && changed)) {
            setPositionDraft({ version, core: result.smiles, atoms })
            return
          }
        }
        await onSave(isBatch ? { smiles: result.smiles, choices, pins } : (result?.smiles ?? structure), () =>
          checkCanvas(version),
        )
      }
    } catch (error) {
      if(['fragment_name_conflict','split_name_conflict'].includes(error.detail?.code)&&shellRef.current&&
         (version===canvasVersion.current||submittedDrawing===drawingBody(instance.current))){
        setNameReview(error.detail)
      }else if (error.name!=='AbortError') setError(error.message || '无法保存当前结构，请检查连接位置。')
    }
    finally { setSaving(false) }
  }

  function previewTree() {
    if (!ready || saving || previewing || !splitConfig?.treePath) return
    const version=canvasVersion.current
    return recognize('本机正在按原片段分层拆分…',splitConfig.treePath,splitConfig.treeBody,result=>{
      checkPreview(result,version)
      setTree({...result,version})
    })
  }

  async function saveTree() {
    if (!tree?.preview_id || saving) return
    setSaving(true)
    try {
      checkCanvas(tree.version)
      await splitConfig.applyTree(tree.preview_id)
      onClose()
    } catch (e) {
      setTree(null)
      setError(e.message||'请重新预览分层方案。')
    } finally { setSaving(false) }
  }

  async function previewSplit() {
    if (!ready || saving || previewing || !canSplit) return
    const version=canvasVersion.current
    setMatching(true); setError('')
    try {
      const structure = await exportMolfileWithAliases(instance.current, customPortsRef.current)
      checkCanvas(version)
      if (!structure) { setError('请先在画布上编辑拆分模板。'); return }
      await checkSplit(structure, version)
    } catch (error) {
      setSplitPreview(null)
      setError(error.message || '无法匹配当前模板，请检查骨架与新放置的 R 位。')
    } finally { setMatching(false) }
  }

  function switchMode(next) {
    if (saving || previewing) return
    setMode(next)
    setDrawingPanel(next==='split' ? 'variables' : 'reference')
    setError('')
    setSplitPreview(null)
  }

  async function loadSmiles(event) {
    event.preventDefault()
    if (!ready || saving || previewing || !smilesInput.trim()) return
    setReady(false); setError(''); setSplitPreview(null)
    canvasVersion.current++
    setSelection(null); setRestore(null)
    try { await setMolecule(smilesInput.trim()) }
    catch (error) {
      if (error.name!=='AbortError' && shellRef.current) setError(error.message || 'SMILES 无法载入画布，请检查输入。')
    } finally { if (shellRef.current) setReady(true) }
  }

  async function loadFormulaImage() {
    if (!canRecognize || !formulaImage || !ready || saving || previewing) return
    const version=canvasVersion.current
    setImageResult(null)
    const body = new FormData()
    body.append('file', formulaImage)
    const path = `/structure/image-to-formula?x_sites=${formulaXSites || 0}`
    await recognize('正在识别通式图片…',path,body,async (result,signal)=>{
      checkCanvas(version)
      await setMolecule(result.smiles,version,signal)
      if (signal.aborted) return
      setSmilesInput(result.smiles)
      setImageResult(result)
    })
  }

  function toggleDrawingPanel(next) {
    setSelection(null)
    const open = next !== drawingPanel
    if (open && next==='image' && !saving && !previewing) prepareAI('image')
    setDrawingPanel(open ? next : null)
    if (open) requestAnimationFrame(()=>{
      const pane = panelRef.current
      const shell = shellRef.current
      if (pane && shell && pane.getBoundingClientRect().top >= shell.getBoundingClientRect().bottom) {
        pane.scrollIntoView({block:'nearest'})
      }
    })
  }

  function fitDrawing() {
    const drawing = instance.current.editor
    const structure = drawing.struct()
    if (structure.isBlank()) return
    drawing.zoom(1.5)
    drawing.centerViewportAccordingToStruct(structure)
    drawing.event.zoomChanged.dispatch()
  }

  function panelButton(panel, label, name, Icon) {
    return <button type="button" className="drawing-tool" aria-label={name} title={name}
      aria-controls={panelId} aria-expanded={drawingPanel===panel} onClick={()=>toggleDrawingPanel(panel)}>
      {Icon && <Icon size={16} aria-hidden="true"/>}{label}
    </button>
  }

  const canvas = <div ref={shellRef} className="ketcher-shell">
    <Editor staticResourcesUrl="/ketcher/" structServiceProvider={provider}
      disableMacromoleculesEditor
      buttons={KETCHER_SIMPLIFIED_BUTTONS}
      onError={event => setError(String(event?.message || event))}
      onInit={async ketcher => {
        if (!shellRef.current) return
        instance.current = ketcher
        try {
          try {
            ketcher.editor.render.updateOptions(JSON.stringify(CHEMDRAW_CANVAS_SETTINGS))
          } catch { /* ignore unsupported render options */ }
          formatAtomLabels(ketcher.editor.render.paper, xCountRef)
          scaffoldXCleanupRef.current?.()
          if (formulaXSites || isBatch) scaffoldXCleanupRef.current = showScaffoldXLabels(ketcher.editor.render, xCountRef)
          if (value) {
            await setMolecule(value)
            // The opened structure is the starting point for Undo, not an edit.
            if (representativeId || canvasDraft) {
              initialDrawing.current=drawingBody(ketcher)
            }
            ketcher.editor.clearHistory()
            ketcher.editor.event.change.dispatch()
          }
        } catch (error) {
          if (error.name==='AbortError' || !shellRef.current || instance.current!==ketcher) return
          setError(error.message || '初始结构加载失败，可以重新绘制或修改 SMILES 后载入。')
        }
        if (shellRef.current && instance.current===ketcher) setReady(true)
      }}/>
  </div>

  const referenceLabel = isFragment ? '正文片段对照' : value&&isFormula ? '对照编辑前的通式' : '编辑说明'
  const hasReference = isFragment || Boolean(value && isFormula)

  const pending = imagePending || selecting || (!ready&&!error ? '正在载入结构…'
    : matching ? '正在匹配子位点…'
    : saving&&!corePlan ? (previewCore?'正在核对母核变化…':'正在处理画布结构…') : '')
  return <Modal title={title} pending={pending} onClose={close} closeDisabled={closeDisabled} wide captureEscape adjustable>
    {tree&&<FragmentTree plan={tree} busy={saving} onBack={()=>setTree(null)} onSave={saveTree}/>}
    <div className="drawing-toolbar" role="group" aria-label="结构编辑工具">
      {canSplit&&<div className="chips editor-mode-tabs" role="tablist" aria-label="片段编辑方式">
        <button type="button" role="tab" className={'chip '+(mode==='replace'?'selected':'')} aria-selected={mode==='replace'}
          disabled={saving||previewing} onClick={()=>switchMode('replace')}>修改此片段</button>
        <button type="button" role="tab" className={'chip '+(mode==='split'?'selected':'')} aria-selected={mode==='split'}
          disabled={saving||previewing} onClick={()=>switchMode('split')}>{splitConfig.nested?'继续拆分取代基':'进一步拆分取代基'}</button>
      </div>}
      {canSplit&&splitConfig.treePath&&<button type="button" className="drawing-tool" disabled={!ready||saving||previewing}
        onClick={previewTree}>自动提取取代基的共同结构</button>}
      <button type="button" className="drawing-tool" disabled={!ready||saving||previewing} onClick={fitDrawing}>
        <Focus size={16} aria-hidden="true"/>适应画布
      </button>
      <div className="drawing-tool-hint" aria-live="polite">
        {toolHint
          ? <><strong>{toolHint.label}</strong>{toolHint.tip&&<span>{toolHint.tip}</span>}</>
          : <span>{draftStatus||'悬停或点击画板工具查看中文说明'}</span>}
      </div>
      <div className="drawing-panel-controls">
        {(direct||isFormula)&&panelButton('smiles','SMILES','通过 SMILES 载入结构',null)}
        {canRecognize&&panelButton('image','图片识别','从图片识别通式',ImageIcon)}
        {(hasReference||hint)&&panelButton('reference',hasReference?'原图对照':'编辑说明',referenceLabel,ScanLine)}
        {allowCustomVar&&panelButton('variables','变量','变量设置',Type)}
      </div>
    </div>
    <div inert={saving || previewing || !ready ? '' : undefined} className={'structure-editor-workspace'+(drawingPanel?' with-drawing-panel':'')}>
      <div className="drawing-sidebar" id={panelId} ref={panelRef} hidden={!drawingPanel}>
        {canRecognize&&<section className="drawing-panel" hidden={drawingPanel!=='image'} aria-label="图片识别">
          <h3>从图片识别通式</h3>
          <p>上传单个通式的 PNG 或 JPEG 截图。图片将发送给识图模型，结果可在画布编辑。</p>
          <div className="drawing-fields">
            <Field label="通式图片"><input type="file" accept="image/png,image/jpeg" disabled={saving||previewing}
              onChange={event=>{setFormulaImage(event.target.files[0] || null); setImageResult(null); setError('')}}/></Field>
            <button type="button" className="button secondary" disabled={!ready||saving||previewing||!formulaImage}
              onClick={loadFormulaImage}>{previewing?'正在识别…':'识别并载入画布'}</button>
          </div>
          {imagePreview&&<img className="formula-upload-preview" src={imagePreview} alt="待识别的通式原图"/>}
          {imageResult&&<div className="drawing-panel-notice" role="status">
            <p>候选已载入。保存前请对照原图核对变量、键型和立体标记。</p>
            {imageResult.variables.length>0&&<p>识别出的变量为 {imageResult.variables.join('、')}。</p>}
            {imageResult.warnings.length>0&&<ul>{imageResult.warnings.map((warning,index)=><li key={index}>{warning}</li>)}</ul>}
          </div>}
        </section>}
        {drawingPanel==='smiles'&&<section className="drawing-panel" aria-label="SMILES 导入">
          <h3>通过 SMILES 载入结构</h3>
          <form className="drawing-fields" onSubmit={loadSmiles}>
            <Field label="结构 SMILES"><input className="mono" maxLength={4000} value={smilesInput}
              disabled={saving||previewing} onChange={event=>setSmilesInput(event.target.value)}/></Field>
            <button type="submit" className="button secondary" disabled={!ready||saving||previewing||!smilesInput.trim()}>载入画布</button>
          </form>
          <p>支持 [*:1]、[R1]、R1、*、[Y1]、[环A]、[C1-C6] 及 ChemDraw SMILES（含 CXSMILES）。{formulaXSites>0?'请沿用原 X 位原子映射编号。':''}</p>
        </section>}
        {drawingPanel==='reference'&&<aside className="drawing-panel drawing-reference" aria-label={referenceLabel}>
          <h3>{isFragment?'正文片段原图':value&&isFormula?'编辑前的通式':'编辑说明'}</h3>
          {isFragment ? <>
            <Mol smiles={value} monochrome substituent alt="编辑前的片段结构图"/>
            <p>{fragmentConnectionNote || (fragmentSites.length>1
              ? `图中波浪线端自左至右依次连接 ${fragmentSites.map(site=>`R${site}`).join('、')}。`
              : `波浪线处接回 R${fragmentSites[0]}。`)}</p>
          </> : value&&isFormula&&<Mol smiles={value} xSites={formulaXSites} monochrome alt="编辑前的通式结构图"/>}
          {hint&&<p>{hint}</p>}
        </aside>}
        {allowCustomVar&&drawingPanel==='variables'&&<section className="drawing-panel" aria-label="变量设置">
          {canChoose ? <SelectionTools action={siteAction} empty={siteAction.empty} representativeId={representativeId} count={formulaXSites} canMerge={isBatch}
            pins={pins} batch={isBatch}
            onUnpin={isBatch||lockGroup ? index=>setPins(items=>items.filter((_,i)=>i!==index)) : null}
            onSavePins={lockGroup && !canvasVersion.current && ready && !saving && !previewing ? async()=>{
              setSaving(true);setError('')
              try { await onSave({lockGroup,pins},()=>checkCanvas(0)) }
              catch (e) { setError(e.message) }
              finally { setSaving(false) }
            }:null}
            onPreview={previewSelection} preview={selection} onApply={loadSelection} onCancel={()=>setSelection(null)}
            onRestore={restore?()=>loadSelection(null):null}/> : <h3>变量设置</h3>}
          {!selection&&<>
          {isBatch&&<AtomChoices choices={choices} action={siteAction} onDeleteR={removeTerminalR} onAdd={applyScaffoldX} onRemove={removeLastX}
            removed={removedX} onRestore={()=>{
              if(removedX?.version===canvasVersion.current)instance.current.editor.undo()
            }}
            onSetR={()=>{if(instance.current?.editor.selection()?.atoms?.[0]===siteAction.id)aliases.applyCustomVar('R'+siteAction.nextR)}}/>}
          {mode==='split'&&canSplit&&<>
            <p>保留 R{splitSite} 的波浪线端，用左侧 R-Group 工具在切口增加子 R 位，预览时会检查重名并显示同组匹配结果。</p>
            {!splitConfig.nested&&<Field label="多子位点写法">
              <select value={displayMode} disabled={saving||previewing}
                onChange={event=>{setDisplayMode(event.target.value); setSplitPreview(null)}}>
                <option value="independent">按子位点分别列举（专利常规写法）</option>
                <option value="paired">按实际配对组合列举</option>
              </select>
            </Field>}
          </>}
          <VariableFields aliases={aliases} disabled={!ready||saving||previewing}
            isFormula={isFormula} formulaXSites={formulaXSites} isBatch={isBatch}
            canChoose={canChoose} splitting={canSplit && mode==='split'} applyScaffoldX={applyScaffoldX}
            customVarNotice={customVarNotice} setCustomVarNotice={setCustomVarNotice}/>
          </>}
        </section>}
      </div>
      {canvas}
    </div>
    {mode==='split'&&splitPreview&&<FragmentSplitPreview splitPreview={splitPreview}/>}
    {nameReview&&<VariableConflicts review={nameReview} canSplit={canSplit} onBack={()=>setNameReview(null)}
      onResolve={()=>resolveNames(switchMode, previewSplit)}/>}
    {corePlan && <CoreDecision plan={corePlan} busy={saving} error={error} onBack={backToCanvas}
      onApply={approveCore} onPosition={choosePosition}/>}
      {positionDraft && batchPositions && (
        <DecisionDialog
          title="设置可变连接位点"
          busy={saving}
          pending="正在提交匹配预览…"
          onBack={cancelPositions}
        >
          <fieldset className="batch-drawing" disabled={saving}>
            <AttachmentEditor
              path={batchPositions.path}
              expectedHead={batchPositions.expectedHead}
              rule={batchPositions.rule}
              core={positionDraft.core}
              atoms={positionDraft.atoms}
              cancel={cancelPositions}
              apply={applyPositions}
            />
            {error && (
              <p className="field-error" role="alert">
                {error}
              </p>
            )}
          </fieldset>
        </DecisionDialog>
      )}
    {confirmExit&&<DecisionDialog title="关闭画布？" onBack={()=>setConfirmExit(false)}>
      <p>{!hasUnsavedDrawing()?'画布已暂存，可在「个人备选」继续编辑。':
        '最新修改尚未成功暂存，立即关闭可能丢失本次修改。'}</p>
      <p>关闭不会创建或修改项目稿。</p>
      <div className="modal-footer">
        <button className="button secondary" data-initial-focus onClick={()=>setConfirmExit(false)}>继续绘制</button>
        <button className="button primary" onClick={onClose}>关闭画布</button>
      </div>
    </DecisionDialog>}
    <div className="modal-footer">
      {error&&<span className={'field-error'+(isBatch?' drawing-error':'')} role="alert">{error}</span>}
      {isBatch&&cleared!==null&&<button type="button" className="button secondary small" disabled={!ready||saving||previewing}
        onClick={()=>{if(cleared===canvasVersion.current)instance.current.editor.undo()}}>撤销清空</button>}
      {isBatch&&cleared===null&&<button type="button" className="text-button" disabled={!ready||saving||previewing||!!selection}
        onClick={()=>{
          const editor=instance.current.editor
          const atoms=[...editor.struct().atoms.keys()]
          if(!atoms.length)return
          editor.selection(null)
          editor.update(fromFragmentDeletion(editor.render.ctab,{atoms}))
          setCleared(canvasVersion.current)
        }}>清空本次绘图</button>}
      {retrySavedCore&&<button type="button" className="button secondary" disabled={!ready||saving||previewing}
        onClick={retrySaved}>重算已保存的图</button>}
      {cdxmlUrl&&mode!=='split'&&<a className="button secondary" href={cdxmlUrl}>下载当前版本 CDXML</a>}
      <button type="button" className="button secondary" disabled={saving||previewing} onClick={close}>取消</button>
      {mode==='split'&&canSplit&&<button type="button" className="button secondary" disabled={!ready||saving||previewing}
        onClick={previewSplit}>{previewing?'正在匹配…':'预览拆分效果'}</button>}
      {isBatch&&mode!=='split'&&<button type="button" className="button secondary" disabled={!ready||saving||previewing||!!selection}
        onClick={()=>save(true)}>设置可变连接位点</button>}
      <button className="button primary" disabled={!ready||saving||previewing||!!selection} onClick={save}>
        {saving?(isBatch?'正在检查通式…':previewCore?'正在核对…':'正在保存…'):mode==='split'?'保存拆分方案':submitLabel}
      </button>
    </div>
  </Modal>
}

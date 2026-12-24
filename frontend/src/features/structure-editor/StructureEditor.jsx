import React, { useEffect, useId, useRef, useState } from 'react'
import { fromAtomsAttrs, fromOneAtomDeletion, fromFragmentDeletion, KetSerializer } from 'ketcher-core'
import { Editor } from 'ketcher-react'
import { StandaloneStructServiceProvider } from 'ketcher-standalone'
import { Focus, ImageIcon, ScanLine, Type } from 'lucide-react'
import 'ketcher-react/dist/index.css'
import { Field, Modal, Mol } from '../../components/WorkbenchUi'
import { api, discardTicket } from '../../services/api'
import {VariableConflicts} from '../formulas/VariableConflicts'
import FragmentTree from './FragmentTree'
import { prepareAI, usePreviewRequest } from '../../services/aiPreview'
import { DecisionDialog, planBlocked, usePreviewTicket } from '../revisions/RevisionSave'
import { AtomChoices, SelectionTools, selectedSites, selectionKey } from './CanvasSelection'
import { CHEMDRAW_CANVAS_SETTINGS, installKetcherLocalization, KETCHER_SIMPLIFIED_BUTTONS } from './ketcherConfig'
import { CUSTOM_VAR_PATTERN, CUSTOM_SITE_AAM_OFFSET, isScaffoldXAtom, showScaffoldXLabels, formatAtomLabels, rGroupNumberFromMask, exportMolfileWithAliases, showFragmentAttachments } from './ketcherCanvas'
import { CoreDecision } from '../formulas/CoreDecision'

// Ketcher may deliver the initial change event after the canvas is ready.
// Save the actual drawing without selection state, independent of change events.
const drawingBody = ketcher => new KetSerializer().serialize(ketcher.editor.struct())
const provider = new StandaloneStructServiceProvider()
const CORE_PRESETS = ['X', 'Y', 'Z', 'X1', 'X2', 'X3', 'Y1', 'Ra', 'Rb', 'R1a', 'R1b', '环A', '环B']
const SPLIT_PRESETS = ['Ra', 'Rb', 'R1a', 'R1b', 'Y1', 'Y2', 'Z']
const CHAIN_PRESETS = [[1, 6], [1, 4], [1, 3], [0, 4], [2, 6]]

export default function StructureEditor({ value, previewCore, retrySavedCore, onSave, onClose, title = 'Ketcher 结构编辑',
                                          hint, submitLabel = '使用此结构', direct = false, cdxmlUrl,
                                          formulaXSites: initialXSites = null, batchChoices, representativeId,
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
  const [choices, setChoices] = useState(batchChoices)
  const xHistory=useRef(new WeakMap())
  const [removedX,setRemovedX]=useState(null)
  const [cleared,setCleared]=useState(null)
  // Ketcher swaps the same AtomAttr data pair on undo/redo. Track only
  // actions that change the option list, never infer it from atom numbers.
  function rememberX(action,next){
    const op=action.operations.find(o=>o.data?.attribute==='aam')
    if(!op?.data2)return
    xHistory.current.set(op.data,next)
    xHistory.current.set(op.data2,choices)
  }
  const [pins, setPins] = useState(batchPins)
  const [draftStatus,setDraftStatus] = useState('')
  const draftVersion = useRef(0)
  const savedDraftVersion = useRef(0)
  const [confirmExit,setConfirmExit] = useState(false)
  const draftSettings = useRef({choices,pins,version:0})
  const formulaXSites = isBatch ? Object.keys(choices).length : initialXSites
  const xCountRef = useRef(formulaXSites || 0)
  const [selection, setSelection] = useState(null)
  const [siteAction,setSiteAction]=useState({})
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
  const [nameReview,setNameReview] = useState(null)
  const [splitPreview, setSplitPreview] = useState(null)
  const [tree, setTree] = useState(null)
  usePreviewTicket(tree?.preview_id)
  const [matching, setMatching] = useState(false)
  const [imagePending, setImagePending] = useState('')
  const recognize = usePreviewRequest(setImagePending,setError)
  const previewing = matching || Boolean(imagePending || selecting)
  const [customVarInput, setCustomVarInput] = useState('')
  const [customVarNotice, setCustomVarNotice] = useState('')
  const [chainMin, setChainMin] = useState('1')
  const [chainMax, setChainMax] = useState('6')
  const [formulaImage, setFormulaImage] = useState(null)
  const [imagePreview, setImagePreview] = useState('')
  const [imageResult, setImageResult] = useState(null)
  const [toolHint, setToolHint] = useState(null)
  const isFormula = formulaInput || formulaXSites !== null
  const canChoose = isBatch || Boolean(previewCore)
  const canRecognize = isFormula && document.documentElement.dataset.localOnly!=='true'
  const isFragment = fragmentSites !== null
  const [drawingPanel, setDrawingPanel] = useState(isFragment ? 'reference' : isFormula ? 'variables' : hint ? 'reference' : null)
  const panelId = useId()
  const panelRef = useRef(null)
  const useMolfile = isFormula || isFragment || outputMolfile
  const canSplit = Boolean(splitConfig && isFragment && fragmentSites.length === 1)
  const splitSite = canSplit ? fragmentSites[0] : null
  const allowCustomVar = isFormula || (canSplit && mode === 'split')
  const varPresets = (canSplit && mode === 'split')
    ? SPLIT_PRESETS
    : isBatch ? ['L','环A','环B','Y','Z','Y1','Ra','Rb','R1a','R1b']
    : (canChoose ? ['L',...CORE_PRESETS] : CORE_PRESETS).filter(name => {
      if (!formulaXSites) return true
      const m = name.match(/^X(\d+)$/)
      return !m || Number(m[1]) > formulaXSites
    })
  const backToCanvas = () => { setCorePlan(null); setError('') }
  const closeDisabled = Boolean(saving || matching || selecting)
  const close = () => {
    if (closeDisabled) return
    if (imagePending) imagePending.stop()
    if (tree) { setTree(null); return }
    if (canvasDraft && draftVersion.current !== savedDraftVersion.current) {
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

  // Only expose deletion for a single terminal R connected by one single
  // bond. Ketcher's native action keeps the operation on its undo stack.
  function terminalR(struct,id){
    const atom=struct.atoms.get(id)
    if(!atom)return null
    const port=atom.label==='R#'&&atom.rglabel?rGroupNumberFromMask(atom.rglabel):null
    const label=atom.alias||(port?'R'+port:atom.label)
    if(!/^R[1-9]\d*$/.test(label))return null
    const links=[]
    struct.bonds.forEach(b=>{if(b.begin===id||b.end===id)links.push(b)})
    if(links.length!==1||links[0].type!==1)return null
    const neighbor=links[0].begin===id?links[0].end:links[0].begin
    let degree=0
    struct.bonds.forEach(b=>{if(b.begin===neighbor||b.end===neighbor)degree++})
    return degree>1?label:null
  }
  function removeTerminalR(){
    const editor=instance.current?.editor
    const {atoms=[],bonds=[]}=editor?.selection()||{}
    if(atoms.length!==1||bonds.length||atoms[0]!==siteAction.id||!siteAction.removable||
       terminalR(editor.struct(),atoms[0])!==siteAction.removable)return
    editor.selection(null)
    editor.update(fromOneAtomDeletion(editor.render.ctab,atoms[0]))
    setCustomVarNotice('已删除 '+siteAction.removable+' 及连接键，可撤销')
  }

  // Observe Ketcher's selection pipeline without modifying its event value.
  useEffect(()=>{
    const ketcher=instance.current
    if(!ready||!ketcher||!canChoose)return
    const editor=ketcher.editor
    let frame
    function sync(){
      const {atoms=[],bonds=[]}=editor.selection()||{}
      const struct=editor.struct()
      const one=atoms.length===1&&!bonds.length
      const atom=one&&struct.atoms.get(atoms[0])
      const x=isScaffoldXAtom(atom,formulaXSites)?Number(atom.aam):0
      const occupied=new Set()
      let last
      struct.atoms.forEach((a,id)=>{
        if(isScaffoldXAtom(a,formulaXSites)&&a.aam===formulaXSites)last=a
        const port=customPortsRef.current.get(id)||(a.label==='R#'&&a.rglabel?rGroupNumberFromMask(a.rglabel):0)
        if(port)occupied.add(port)
        if(a.aam>CUSTOM_SITE_AAM_OFFSET)occupied.add(a.aam-CUSTOM_SITE_AAM_OFFSET)
        const label=/^R(\d+)$/.exec(a.alias||a.label)
        if(label)occupied.add(Number(label[1]))
      })
      let nextR=0
      if(atom&&!atom.aam&&!atom.alias&&!atom.isPseudo?.()&&atom.label!=='R#'&&!atom.charge&&!atom.isotope){
        const links=[]
        struct.bonds.forEach(b=>{if(b.begin===atoms[0]||b.end===atoms[0])links.push(b)})
        if(links.length===1&&links[0].type===1){
          nextR=1
          while(occupied.has(nextR))nextR++
          if(nextR>32)nextR=0
        }
      }
      const removable=atom&&terminalR(struct,atoms[0])
      setSiteAction({removable,x,nextR,bond:bonds.length===1&&atoms.length<=2,multiple:atoms.length>1,element:atom?.label,id:one?atoms[0]:null,last:last?.label,empty:!atoms.length&&!bonds.length})
    }
    function schedule(value){
      cancelAnimationFrame(frame)
      frame=requestAnimationFrame(sync)
      return value
    }
    sync()
    editor.event.selectionChange.add(schedule)
    ketcher.changeEvent.add(schedule)
    return ()=>{
      cancelAnimationFrame(frame)
      editor.event.selectionChange.remove(schedule)
      ketcher.changeEvent.remove(schedule)
    }
  },[ready,canChoose,formulaXSites])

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
      setRemovedX(null)
      for(const op of action?.operations||[]){
        const values=xHistory.current.get(op.data)
        if(values){
          xCountRef.current=Object.keys(values).length
          setChoices(values)
        }
      }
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

  useEffect(()=>{
    const ketcher=instance.current
    if(!canvasDraft||!ready||!isBatch||!ketcher)return
    let timer,active=true
    const queue=()=>{
      // A delayed load notification is not an edit. Never suppress a changed
      // X domain, pin, or an undo after the user has started editing.
      if(!draftVersion.current&&initialDrawing.current&&
          draftSettings.current.choices===choices&&draftSettings.current.pins===pins){
        try{
          if(drawingBody(ketcher)===initialDrawing.current)return
        }catch{/* An unreadable canvas still needs the normal unsaved-change guard. */}
      }
      clearTimeout(timer)
      const sequence=++draftVersion.current
      setDraftStatus('改动尚未试算 · 正在暂存…')
      timer=setTimeout(async()=>{
        const fresh=()=>active&&sequence===draftVersion.current
        try{
          const molfile=await exportMolfileWithAliases(ketcher,customPortsRef.current)
          if(!fresh())return
          if(!ketcher.editor.struct().atoms.size){
            setDraftStatus('画布已清空，原暂存仍保留')
            return
          }
          if(!molfile)throw new Error('empty')
          await api(canvasDraft.path,{method:'PUT',body:{editor:canvasDraft.editor,sequence,
            expected_head:canvasDraft.head,mode:canvasDraft.mode,molfile,choices,pins}})
          if(fresh()){
            savedDraftVersion.current=sequence
            setDraftStatus('已暂存到个人备选 · 尚未试算')
          }
        }catch(e){
          if(fresh())setDraftStatus(e.status===409?'暂存冲突 · 请检查当前稿':'这次修改未暂存 · 请检查结构或连接')
        }
      },750)
    }
    ketcher.changeEvent.add(queue)
    if(draftSettings.current.choices!==choices||draftSettings.current.pins!==pins||
        draftSettings.current.version!==canvasVersion.current)queue()
    draftSettings.current={choices,pins,version:canvasVersion.current}
    return ()=>{active=false;clearTimeout(timer);ketcher.changeEvent.remove(queue)}
  },[ready,canvasDraft,isBatch,choices,pins])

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

  function checkCanvas(version) {
    if (!shellRef.current) throw new DOMException('编辑已结束。','AbortError')
    if (version!==canvasVersion.current) throw new Error('画布已修改，请按当前画法重新核对。')
  }

  async function setMolecule(smiles, version=canvasVersion.current) {
    const ketcher=instance.current
    if (!useMolfile) {
      await ketcher.setMolecule(smiles)
      return
    }
    const response = await fetch('/api/structure/molfile?'+new URLSearchParams({
      smiles, x_sites:formulaXSites || 0, substituent:isFragment,
    }))
    if (!response.ok) {
      const {detail}=await response.json().catch(()=>({}))
      throw new Error(typeof detail==='string' ? detail : '无法转换当前结构，请检查 SMILES。')
    }
    const molfile=await response.text()
    const customHeader = response.headers.get('X-Custom-Labels')
    // RDKit can write numbered CXSMILES placeholders as "NOT [H]" query atoms.
    // Ketcher accepts the same R-group records with an explicit R# atom type.
    const compatibleMolfile = molfile.replace(/^(M  V30 \d+ )"NOT \[H\]"(?= [^\r\n]* RGROUPS=\(1 \d+\))/gm, '$1R#')
    checkCanvas(version)
    if (ketcher!==instance.current) throw new DOMException('画板已切换。','AbortError')
    const editor = ketcher.editor
    const previous = editor.struct()
    await ketcher.setMolecule(compatibleMolfile)
    if (ketcher!==instance.current || !shellRef.current) throw new DOMException('画板已切换。','AbortError')
    const struct = editor.struct()
    // Ketcher resolves the load promise even when its converter rejects a molecule.
    if (struct===previous || !struct.atoms.size) {
      throw new Error('SMILES 已解析，但画布未能载入结构。请检查变量标记和键型。')
    }
    customPortsRef.current.clear()
    if (customHeader) {
      const pending = new Map(Object.entries(JSON.parse(customHeader)))
      const updates = []
      struct.atoms.forEach((atom, aid) => {
        const key = String(atom.aam)
        const label = pending.get(key)
        if (!label || !CUSTOM_VAR_PATTERN.test(label) || Number(key) <= CUSTOM_SITE_AAM_OFFSET) return
        pending.delete(key)
        updates.push({aid, label, port: Number(key) - CUSTOM_SITE_AAM_OFFSET})
      })
      if (pending.size) throw new Error('画布未完整载入变量名和对应位置，请重新载入通式。')
      for (const {aid,label,port} of updates) {
        customPortsRef.current.set(aid, port)
        // Keep the original port outside Ketcher's visible atom mapping.
        const action = fromAtomsAttrs(editor.render.ctab, aid, {
          label: 'C', alias: label, rglabel: null, aam: 0,
        }, true)
        editor.update(action, true)
      }
    }
  }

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
      const molfile = await exportMolfileWithAliases(instance.current,customPortsRef.current)
      checkCanvas(version)
      const body = selectedSites(instance.current.editor,molfile,cutBond)
      const key = selectionKey(instance.current.editor)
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
      checkCanvas(version)
      if (pin) {
        if (key!==selectionKey(instance.current.editor)) throw new Error('选区已变化，请重新选择。')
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

  function applyScaffoldX(number, elements) {
    setError(''); setCustomVarNotice('')
    const ketcher = instance.current
    if (!ketcher?.editor) return
    const selectedAtoms = ketcher.editor.selection()?.atoms || []
    if (!selectedAtoms.length) {
      setError('请先在画布中点击选中 1 个骨架原子，再标记骨架 X 位。')
      return
    }
    if (selectedAtoms.length > 1) {
      setError('一次请只选中 1 个骨架原子。')
      return
    }
    const aid = selectedAtoms[0]
    const struct = ketcher.editor.struct()
    const atom = struct.atoms.get(aid)
    if (!atom) return
    const isDummySite = atom.label === 'R#' || atom.label === '*' || Boolean(atom.alias) || Boolean(atom.isPseudo?.())
    if (isDummySite) {
      setError('请先选中环上或骨架上的真实原子（不要选中 R 位）。')
      return
    }
    if (isBatch && number) {
      const allowed = elements || choices['X'+number]
      if (atom.charge || atom.isotope || !allowed?.some(v=>(v==='CH'?'C':v)===atom.label)) {
        setError('请让 X 位取值包含选中元素。暂不支持带电或同位素原子。')
        return
      }
      let conflict = false
      struct.atoms.forEach((other,otherId)=>{
        if (otherId!==aid && (other.aam===number || other.alias==='X'+number)) conflict = true
      })
      if (conflict || (atom.aam && atom.aam!==number)) {
        setError('该位置或编号已有变量。移动前请先清除原标记。')
        return
      }
    }
    if (number === 0) {
      const action = fromAtomsAttrs(ketcher.editor.render.ctab, aid, { aam: 0 }, false)
      ketcher.editor.update(action)
      setCustomVarNotice('已清除选中原子的骨架 X 标记')
      return
    }
    struct.atoms.forEach((other, otherId) => {
      if (otherId !== aid && other.aam === number) {
        const clearAction = fromAtomsAttrs(ketcher.editor.render.ctab, otherId, { aam: 0 }, false)
        ketcher.editor.update(clearAction, true)
      }
    })
    const action = fromAtomsAttrs(ketcher.editor.render.ctab, aid, { aam: number }, false)
    const next=elements&&{...choices,['X'+number]:elements}
    if (next) {
      rememberX(action,next)
      xCountRef.current=number
    }
    ketcher.editor.update(action)
    if(next)setChoices(next)
    setCustomVarNotice(`已将选中骨架原子标为 X${number}`)
  }

  function removeLastX(number) {
    const editor = instance.current?.editor
    if (!editor || !isBatch || number!==formulaXSites) return
    const {atoms=[],bonds=[]}=editor.selection()||{}
    const atom=atoms.length===1?editor.struct().atoms.get(atoms[0]):null
    if(bonds.length||(atoms.length&&(!isScaffoldXAtom(atom,number)||atom.aam!==number))){
      setError('请选择 X'+number+' 后再移除。')
      return
    }
    setError('')
    const next = {...choices}
    delete next['X'+number]
    editor.struct().atoms.forEach((atom,aid)=>{
      if (isScaffoldXAtom(atom,number) && atom.aam===number) {
        const action=fromAtomsAttrs(editor.render.ctab,aid,{aam:0},false)
        rememberX(action,next)
        editor.update(action)
        setRemovedX({version:canvasVersion.current,number,values:choices['X'+number]})
      }
    })
    xCountRef.current = number-1
    setChoices(next)
    setCustomVarNotice('已移除 X'+number+' 及其取值')
  }

  function applyCustomVar(rawName) {
    const label = (rawName ?? customVarInput).trim()
    setError(''); setCustomVarNotice('')
    if (!label) {
      setError('请先输入自定义变量名（例如 X、Y、Z、X1、Y1、R1a、Ra、Rb）。')
      return
    }
    if (!CUSTOM_VAR_PATTERN.test(label)) {
      setError('中文变量名支持环A至环Z。英文变量名以字母开头，允许字母、数字、下划线、连字符或撇号，最多 12 位。')
      return
    }
    const ketcher = instance.current
    if (!ketcher?.editor) return
    ketcher.editor.hover(null)
    const sel = ketcher.editor.selection()
    const selectedAtoms = sel?.atoms || []
    if (!selectedAtoms.length) {
      setError('请先在画布中点击选中 1 个原子或 R 位，再点击「应用到选中原子」。')
      return
    }
    if (selectedAtoms.length > 1) {
      if (canChoose) return previewSelection({label})
      setError('一次请只选中 1 个原子，避免多个位置重名。')
      return
    }
    const aid = selectedAtoms[0]
    const atom = ketcher.editor.struct().atoms.get(aid)
    if (!atom) return
    if (canChoose && !atom.alias && atom.label!=='R#' && atom.label!=='*' && !atom.isPseudo?.() &&
        /^(?:环[A-Z]|L\d*|C\d+-C\d+)$/.test(label)) {
      return previewSelection({label})
    }
    if (isFormula && formulaXSites > 0) {
      const xMatch = label.match(/^X(\d+)$/)
      if (xMatch && Number(xMatch[1]) >= 1 && Number(xMatch[1]) <= formulaXSites) {
        const isDummySite = atom.label === 'R#' || atom.label === '*' || Boolean(atom.alias) || Boolean(atom.isPseudo?.())
        if (!isDummySite) {
          applyScaffoldX(Number(xMatch[1]))
          return
        }
        setError(`${label} 是骨架原子变量，请选中骨架原子标为 ${label}，或给末端 R 位换用其他变量名（如 X${formulaXSites + 1}、Y1、Ra）。`)
        return
      }
    }
    if (isFormula && formulaXSites > 0 && atom.aam >= 1 && atom.aam <= formulaXSites) {
      setError(`该位置当前是骨架原子变量 X${atom.aam}；如需改成普通 R 位，请先点击「清除 X 标记」。`)
      return
    }
    let siteNum = customPortsRef.current.get(aid) || 0
    if (!siteNum && atom.label === 'R#' && atom.rglabel) {
      siteNum = rGroupNumberFromMask(atom.rglabel)
    } else if (!siteNum && atom.aam > CUSTOM_SITE_AAM_OFFSET) {
      siteNum = atom.aam - CUSTOM_SITE_AAM_OFFSET
    }
    if (canSplit && mode === 'split' && siteNum === splitSite) {
      setError('不能改写接回主通式的波浪线端点，请选中要拆出的新支链端点。')
      return
    }
    // Reject duplicate display names across two different atoms on the canvas.
    let duplicateId = null
    const occupiedPorts = new Set()
    let portInUseByOther = false
    const rMatch = label.match(/^R([1-9]\d*)$/)
    const rNum = rMatch ? Number(rMatch[1]) : 0
    ketcher.editor.struct().atoms.forEach((other, otherId) => {
      if (otherId === aid) return
      const otherAlias = (other.alias || '').trim()
      const otherPseudo = other.isPseudo?.() ? (other.label || '').trim() : ''
      const otherR = other.label === 'R#' && other.rglabel ? rGroupNumberFromMask(other.rglabel) : 0
      const otherDisplay = otherAlias || otherPseudo || (otherR ? `R${otherR}` : '')
      if (otherDisplay === label) duplicateId = otherId
      const otherPort = customPortsRef.current.get(otherId) || otherR || (other.aam > CUSTOM_SITE_AAM_OFFSET ? other.aam - CUSTOM_SITE_AAM_OFFSET : 0)
      if (otherPort) occupiedPorts.add(otherPort)
      if (/^R[1-9]\d*$/.test(otherDisplay)) occupiedPorts.add(Number(otherDisplay.slice(1)))
      if (rNum > 0 && otherPort === rNum) portInUseByOther = true
    })
    if (duplicateId!==null) {
      let next=1
      while(occupiedPorts.has(next))next++
      // Keep the edit target selected. Adding the occupied atom to the selection
      // turns a corrected name into a multi-atom cut on the next Apply.
      ketcher.editor.hover({map:'atoms',id:duplicateId})
      setError('画布中已存在变量 '+label+'。请为选中位置换个名称，例如 R'+next+'。')
      return
    }
    const isNativeR = rNum >= 1 && rNum <= 32 && !portInUseByOther && (siteNum === 0 || siteNum === rNum)
    // Undoing a change back to the original R number must restore the
    // alias on the same port, including non-consecutive numbers.
    if (siteNum > 0) {
      customPortsRef.current.set(aid, siteNum)
    }
    const attrs = isNativeR
      ? { label: 'R#', rglabel: 1 << (rNum - 1), alias: null, aam: 0 }
      : { label: 'C', alias: label, rglabel: null, aam: 0 }
    const action = fromAtomsAttrs(ketcher.editor.render.ctab, aid, attrs, true)
    ketcher.editor.update(action)
    setCustomVarInput(label)
    setCustomVarNotice(isBatch && /^X[1-9]\d*$/.test(label)
      ? `${label} 目前是片段名称。如要限定单个原子的取值，请撤销改名后点「设为 X 位」。`
      : `已将选中位置设为 ${label}`)
  }

  function applyChainLength(minOverride, maxOverride) {
    setError(''); setCustomVarNotice('')
    const minVal = Number(minOverride ?? chainMin)
    const maxVal = Number(maxOverride ?? chainMax)
    if (!Number.isInteger(minVal) || !Number.isInteger(maxVal) || minVal < 0 || maxVal < 1 || maxVal > 20 || minVal > maxVal) {
      setError('碳链长度范围需为 0～20 的整数，且最短碳数不大于最长碳数（如 C1-C6、C0-C4）。')
      return
    }
    const ketcher = instance.current
    if (!ketcher?.editor) return
    const selectedAtoms = ketcher.editor.selection()?.atoms || []
    if (!selectedAtoms.length) {
      setError('请先在画布中点击选中两条键中间的碳原子（或末端碳），再设置碳链长度。')
      return
    }
    const aid = selectedAtoms[0]
    const struct = ketcher.editor.struct()
    const atom = struct.atoms.get(aid)
    if (canChoose && (selectedAtoms.length > 1 ||
        !(atom?.alias || atom?.label==='R#' || atom?.label==='*' || atom?.isPseudo?.()))) {
      return previewSelection({label:`C${minVal}-C${maxVal}`})
    }
    if (selectedAtoms.length > 1) {
      setError('一次请只选中 1 个碳原子节点。')
      return
    }
    const incident = []
    struct.bonds.forEach(bond => {
      if (bond.begin === aid || bond.end === aid) incident.push(bond)
    })
    if (incident.length < 1 || incident.length > 2 || incident.some(bond => bond.type !== 1)) {
      setError('可变碳链仅支持连接 1～2 条单键的节点（例如两条斜线中间的碳或末端碳）。')
      return
    }
    setChainMin(String(minVal))
    setChainMax(String(maxVal))
    applyCustomVar(`C${minVal}-C${maxVal}`)
  }

  async function retrySaved() {
    if (!ready || saving || previewing) return
    const version=canvasVersion.current
    setSaving(true);setError('')
    try {
      const plan=await retrySavedCore()
      checkCanvas(version)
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
      checkCanvas(version)
      if (!plan.preview_id || plan.preview_id===corePlan.preview_id || (plan.strict.selected_position??null)!==strategy) {
        throw new Error('未能核对所选拆分方式，请重新预览。')
      }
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

  // A whole drawing may include native R-group stamps, pasted atoms and
  // aliases. Highlight every conflicting pair before serializing the drawing.
  function checkDrawingNames() {
    if(!isFormula)return
    const editor=instance.current.editor
    const positions=new Map()
    const ports=new Set()
    editor.struct().atoms.forEach((atom,id)=>{
      const port=atom.label==='R#'&&atom.rglabel?rGroupNumberFromMask(atom.rglabel):0
      if(port)ports.add(port)
      const custom=customPortsRef.current.get(id)
      if(custom)ports.add(custom)
      const name=isScaffoldXAtom(atom,formulaXSites)?'X'+atom.aam:
        atom.alias?.trim()||(port?'R'+port:atom.isPseudo?.()?atom.label.trim():'')
      if(!name||!CUSTOM_VAR_PATTERN.test(name))return
      if(!positions.has(name))positions.set(name,[])
      positions.get(name).push(id)
    })
    const conflicts=[...positions].filter(([,ids])=>ids.length>1)
    if(!conflicts.length)return
    editor.selection({atoms:conflicts.flatMap(([,ids])=>ids)})
    let n=1
    while(positions.has('R'+n)||ports.has(n))n++
    throw new Error(conflicts.map(([label])=>label).join('、')+' 重复出现，已选中冲突位置。请修改新增位置的名称，例如 R'+n+'。')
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
      checkDrawingNames()
      if(isFragment)submittedDrawing=drawingBody(instance.current)
      const structure = useMolfile
        ? await exportMolfileWithAliases(instance.current, customPortsRef.current)
        : await instance.current.getSmiles()
      checkCanvas(version)
      if (!structure) { setError('请先绘制结构。'); return }
      if (mode === 'split' && canSplit) {
        const names=Object.fromEntries((splitPreview?.name_conflicts||[]).map(c=>[c.name,c.suggestion]))
        if(!splitPreview){
          const preview=await splitConfig.onPreviewSplit(structure,displayMode)
          checkCanvas(version)
          if(preview.name_conflicts?.length){
            setNameReview({code:'split_name_conflict',message:'以下名称已在当前通式中使用。',conflicts:preview.name_conflicts,preview})
            return
          }
        }
        await splitConfig.onApplySplit(structure, displayMode, ()=>checkCanvas(version),names)
        onClose()
      } else if (previewCore) {
        const plan = await previewCore(structure)
        checkCanvas(version)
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
        await onSave(isBatch ? {smiles:result.smiles,choices,pins,...(pickPositions===true?{pickPositions:true}:{})} : result?.smiles ?? structure, ()=>checkCanvas(version))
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
      if (version!==canvasVersion.current) {
        discardTicket(result.preview_id)
        checkCanvas(version)
      }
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
      const preview=await splitConfig.onPreviewSplit(structure, displayMode)
      checkCanvas(version)
      if(preview.name_conflicts?.length){
        setNameReview({code:'split_name_conflict',message:'以下名称已在当前通式中使用。',conflicts:preview.name_conflicts,preview})
        return
      }
      setSplitPreview(preview)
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
    catch (error) { setError(error.message || 'SMILES 无法载入画布，请检查输入。') }
    finally { setReady(true) }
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
      await setMolecule(result.smiles,version)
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
        } catch (error) { setError(error.message || '初始结构加载失败，可以重新绘制或修改 SMILES 后载入。') }
        setReady(true)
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
            onSetR={()=>{if(instance.current?.editor.selection()?.atoms?.[0]===siteAction.id)applyCustomVar('R'+siteAction.nextR)}}/>}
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
          <p>{isBatch?'环上只换一个原子，用 X 位选择取值。可替换整段结构时用 R 或 L。添加末端 R 位时先画一根键。':
            canChoose ? '框选连接链或整环，点 L 或环A。选单个原子可直接改名。'
            : '先在画布选中一个原子，再应用自定义名称或点选常用标签。'}</p>
          <div className="drawing-fields">
            <Field label="自定义变量名"><input className="mono" maxLength={12}
              placeholder="例如 环A、Y1、R1a"
              value={customVarInput} disabled={!ready||saving||previewing}
              onChange={event=>{setCustomVarInput(event.target.value); setCustomVarNotice('')}}
              onKeyDown={event=>{if (event.key==='Enter') { event.preventDefault(); applyCustomVar() }}}/></Field>
            <button type="button" className="button secondary" disabled={!ready||saving||previewing}
              onClick={()=>applyCustomVar()}>应用到选中原子</button>
          </div>
          {customVarNotice&&<span className="custom-var-notice" role="status">{customVarNotice}</span>}
          <details className="custom-var-presets">
            <summary>常用标签</summary>
            <div className="chips">
              {varPresets.map(preset=><button type="button" key={preset} className="chip" disabled={!ready||saving||previewing}
                onClick={()=>{
                  setCustomVarInput(preset)
                  const count = instance.current?.editor?.selection()?.atoms?.length
                  if (count===1 || (canChoose&&count)) applyCustomVar(preset)
                }}>{preset}</button>)}
            </div>
          </details>
          {isFormula && <details className="custom-var-presets chain-length-controls">
            <summary>碳链长度（如 C1-C6）</summary>
            <p className="muted">{canChoose?'框选一段连续直碳链，设置允许的碳数。':'选中两条斜线中间的碳（或末端碳），设为可变长度直碳链。'}</p>
            <div className="chain-range-row">
              <label><span>C</span><input type="number" aria-label="最短碳数" min={0} max={20} value={chainMin}
                disabled={!ready||saving||previewing} onChange={event=>{setChainMin(event.target.value); setCustomVarNotice('')}}/></label>
              <span className="chain-range-sep">～</span>
              <label><span>C</span><input type="number" aria-label="最长碳数" min={1} max={20} value={chainMax}
                disabled={!ready||saving||previewing} onChange={event=>{setChainMax(event.target.value); setCustomVarNotice('')}}/></label>
              <button type="button" className="button secondary small" disabled={!ready||saving||previewing}
                onClick={()=>applyChainLength()}>设为碳链</button>
            </div>
            <div className="chips">
              {CHAIN_PRESETS.map(([low, high]) => {
                const tag = `C${low}-C${high}`
                return <button type="button" key={tag} className="chip" disabled={!ready||saving||previewing}
                  onClick={()=>{
                    setChainMin(String(low)); setChainMax(String(high))
                    const count = instance.current?.editor?.selection()?.atoms?.length
                    if (count===1 || (canChoose&&count)) applyChainLength(low, high)
                  }}>{tag}</button>
              })}
            </div>
          </details>}
          {isFormula && formulaXSites > 0 && <div className="custom-var-presets">
            <strong>骨架 X 位</strong>
            <div className="chips">
              {Array.from({length: formulaXSites}, (_, idx) => idx + 1).map(num =>
                <button type="button" key={`X${num}`} className="chip" disabled={!ready||saving||previewing}
                  onClick={() => applyScaffoldX(num)}>标为 X{num}</button>)}
              <button type="button" className="chip" disabled={!ready||saving||previewing}
                onClick={() => applyScaffoldX(0)}>清除 X 标记</button>
            </div>
          </div>}
          </>}
        </section>}
      </div>
      {canvas}
    </div>
    {mode==='split'&&splitPreview&&<section className="fragment-split-preview" aria-label="子 R 位拆分预览">
      <div className="split-preview-head">
        <strong>拆分匹配结果</strong>
        <span role="status">已匹配同组 {splitPreview.matched_count} / {splitPreview.total_site_fragments} 种 {splitPreview.site_label || `R${splitPreview.site}`} 片段（覆盖 {splitPreview.matched_molecule_count} 个分子）
          {splitPreview.unmatched_count>0?`，其余 ${splitPreview.unmatched_count} 种保留为具体基团`:''}。</span>
      </div>
      {!!splitPreview.limited_fragments?.length&&<details>
        <summary>搜索达到上限，已保留 {splitPreview.limited_fragments.length} 种原片段</summary>
        {splitPreview.limited_fragments.map(item=><p key={item.smiles}>
          {item.input_ids.join('、')}　<code>{item.smiles}</code>　{item.reason}
        </p>)}
      </details>}
      <div className="split-preview-grid">
        <div className="split-preview-card">
          <strong>{splitPreview.site_label || `R${splitPreview.site}`} 骨架（含 {splitPreview.variables.join('、')}）</strong>
          <Mol smiles={splitPreview.figure} compact monochrome substituent alt="拆分后的子位点骨架"/>
        </div>
        {splitPreview.per_variable_values.map(entry=><div className="split-preview-card" key={entry.name}>
          <strong>{entry.name} 取值（{entry.values.length} 种）</strong>
          <div className="split-value-thumbs">
            {entry.values.map((val, idx)=>val
              ? <Mol key={val} smiles={val} compact monochrome substituent alt={`${entry.name} 取值 ${idx+1}`}/>
              : <span key="H" className="chip">氢 (H)</span>)}
          </div>
        </div>)}
      </div>
    </section>}
    {nameReview&&<VariableConflicts review={nameReview} canSplit={canSplit} onBack={()=>setNameReview(null)}
      onResolve={()=>{
        setNameReview(null)
        if(nameReview.code==='fragment_name_conflict')switchMode('split')
        else if(nameReview.preview)setSplitPreview(nameReview.preview)
        else previewSplit()
      }}/>}
    {corePlan && <CoreDecision plan={corePlan} busy={saving} error={error} onBack={backToCanvas}
      onApply={approveCore} onPosition={choosePosition}/>}
    {confirmExit&&<DecisionDialog title="关闭画布？" onBack={()=>setConfirmExit(false)}>
      <p>{savedDraftVersion.current===draftVersion.current?'画布已暂存，可在「个人备选」继续编辑。':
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

import React, { useEffect, useId, useRef, useState } from 'react'
import { fromAtomsAttrs } from 'ketcher-core'
import { Editor } from 'ketcher-react'
import { StandaloneStructServiceProvider } from 'ketcher-standalone'
import { Focus, ImageIcon, ScanLine, Type } from 'lucide-react'
import 'ketcher-react/dist/index.css'
import { Field, Modal, Mol } from './common'
import { api, discardTicket } from './api'
import FragmentTree from './FragmentTree'
import { prepareAI, usePreviewRequest } from './aiPreview'
import { DecisionDialog, planBlocked, SaveImpact, usePreviewTicket } from './Stage1Save'
import { AtomChoices, SelectionTools, selectedSites, selectionKey } from './CanvasSelection'
import { CHEMDRAW_CANVAS_SETTINGS, installKetcherLocalization, KETCHER_SIMPLIFIED_BUTTONS } from './ketcherConfig'

const provider = new StandaloneStructServiceProvider()
const CUSTOM_VAR_PATTERN = /^(?:[A-Za-z][A-Za-z0-9'_-]{0,11}|环[A-Z])$/
const CUSTOM_SITE_AAM_OFFSET = 1000
const CORE_PRESETS = ['X', 'Y', 'Z', 'X1', 'X2', 'X3', 'Y1', 'Ra', 'Rb', 'R1a', 'R1b', '环A', '环B']
const SPLIT_PRESETS = ['Ra', 'Rb', 'R1a', 'R1b', 'Y1', 'Y2', 'Z']
const CHAIN_PRESETS = [[1, 6], [1, 4], [1, 3], [0, 4], [2, 6]]

function isScaffoldXAtom(atom, count) {
  if (!atom || !(count > 0)) return false
  const aam = Number(atom.aam) || 0
  if (aam < 1 || aam > count) return false
  if (atom.label === 'R#' || atom.label === '*' || atom.alias || atom.isPseudo?.()) return false
  return true
}

function showScaffoldXLabels(render, count) {
  if (!render) return () => {}
  const origUpdate = render.update

  function wrapCtab(ctab) {
    if (!ctab || ctab.__markushXWrapped) return
    const origShowAtoms = ctab.showAtoms
    ctab.showAtoms = function (...args) {
      const saved = []
      this.atomsChanged.forEach((_value, aid) => {
        const reAtom = this.atoms.get(aid)
        const atom = reAtom?.a
        if (!isScaffoldXAtom(atom, count.current)) return
        saved.push({ atom, alias: atom.alias, aam: atom.aam })
        // Render X1/X2 directly at the atom vertex (replacing element symbol & trimming bonds)
        // while keeping the underlying element and numeric AAM intact in the Ketcher model.
        atom.alias = `X${atom.aam}`
        atom.aam = 0
      })
      try {
        return origShowAtoms.apply(this, args)
      } finally {
        for (const entry of saved) {
          entry.atom.alias = entry.alias
          entry.atom.aam = entry.aam
        }
      }
    }
    ctab.__markushXWrapped = true
  }

  render.update = function (...args) {
    wrapCtab(this.ctab)
    return origUpdate.apply(this, args)
  }
  wrapCtab(render.ctab)
  return () => {
    render.update = origUpdate
  }
}

function formatAtomLabels(paper, count) {
  const drawText = paper.text.bind(paper)
  // Change the drawing label before Ketcher measures it. The atom map stays numeric.
  paper.text = (x, y, text) => drawText(x, y, typeof text === 'string'
    ? text.replace(/(^|\n)\.(\d+)\.$/, (match, prefix, number) => {
      const value = Number(number)
      if (value > CUSTOM_SITE_AAM_OFFSET) return ''
      if (value >= 1 && value <= count.current) return `${prefix}X${value}`
      return match
    })
    : text)
}

function rGroupNumberFromMask(rglabel) {
  const mask = Number(rglabel)
  if (!mask) return 0
  for (let idx = 0; idx < 32; idx++) {
    if (mask & (1 << idx)) return idx + 1
  }
  return 0
}

async function exportMolfileWithAliases(ketcher, customPorts = null) {
  const molfile = await ketcher.getMolfile('v3000')
  const struct = ketcher.editor?.struct?.()
  if (!molfile || !struct?.atoms) return molfile

  const customAtoms = []
  let seq = 0
  struct.atoms.forEach((atom, aid) => {
    seq += 1
    const alias = (atom.alias || '').trim()
    const pseudo = atom.isPseudo?.() ? (atom.label || '').trim() : ''
    const customLabel = CUSTOM_VAR_PATTERN.test(alias) ? alias : (CUSTOM_VAR_PATTERN.test(pseudo) ? pseudo : '')
    if (/[^\x00-\x7f]/.test(alias || pseudo) && !CUSTOM_VAR_PATTERN.test(alias || pseudo)) {
      throw new Error('中文变量名仅支持环A至环Z，请检查画布中的标签。')
    }
    if (customLabel) {
      const savedPort = customPorts?.get(aid) || 0
      const aam = savedPort ? CUSTOM_SITE_AAM_OFFSET + savedPort : (Number(atom.aam) || 0)
      customAtoms.push({
        seq,
        label: customLabel,
        aam,
        x: Number(atom.pp?.x ?? 0),
        y: -Number(atom.pp?.y ?? 0),
      })
    }
  })
  if (!customAtoms.length) return molfile

  const lines = molfile.split(/\r?\n/)
  const atomEntries = []
  let inAtomBlock = false
  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim()
    if (trimmed === 'M  V30 BEGIN ATOM') { inAtomBlock = true; continue }
    if (trimmed === 'M  V30 END ATOM') { inAtomBlock = false; continue }
    if (!inAtomBlock) continue
    const match = lines[i].match(/^(M  V30 )(\d+) ("[^"]+"|\S+)(\s+)(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(\d+)(.*)$/)
    if (match) {
      atomEntries.push({
        lineIdx: i,
        prefix: match[1],
        idx: Number(match[2]),
        token: match[3],
        gap: match[4],
        xStr: match[5],
        yStr: match[6],
        zStr: match[7],
        x: parseFloat(match[5]),
        y: parseFloat(match[6]),
        aam: Number(match[8]),
        tail: match[9] || '',
      })
    }
  }

  const matched = new Set()
  for (const custom of customAtoms) {
    let best = null
    let bestDist = Infinity
    for (const entry of atomEntries) {
      if (matched.has(entry.lineIdx)) continue
      const dist = Math.hypot(entry.x - custom.x, entry.y - custom.y)
      if (dist < bestDist) {
        bestDist = dist
        best = entry
      }
    }
    if (!best || bestDist > 0.25) {
      best = atomEntries.find(entry => !matched.has(entry.lineIdx) && entry.idx === custom.seq) || best
    }
    if (!best) throw new Error('无法确定变量的连接位置，请检查画布。')
    matched.add(best.lineIdx)
    const aam = custom.aam || best.aam || 0
    lines[best.lineIdx] = `${best.prefix}${best.idx} "${custom.label}"${best.gap}${best.xStr} ${best.yStr} ${best.zStr} ${aam}${best.tail}`
  }
  return lines.join('\n')
}

function attachmentWave(start, end) {
  const dx=end.x-start.x, dy=end.y-start.y
  const length=Math.hypot(dx,dy)
  if (!length) return null
  const ux=dx/length, uy=dy/length
  const span=Math.min(9,length*.4)
  const bend=span*.45
  const point=(across,along=0)=>[
    start.x+.9*dx-across*uy+along*ux,
    start.y+.9*dy+across*ux+along*uy,
  ].join(',')
  return `M${point(-span)}C${point(-span*2/3,bend)} ${point(-span/3,bend)} ${point(0)}`+
    `C${point(span/3,-bend)} ${point(span*2/3,-bend)} ${point(span)}`
}

function showFragmentAttachments(render, attachmentSites) {
  const update=render.update
  const allowed=attachmentSites?.length ? new Set(attachmentSites.map(site=>`R${site}`)) : null
  let attachments=[]

  function clear() {
    for (const {label,mark} of attachments) {
      label.style.visibility=''
      if (!mark.removed) mark.remove()
    }
    attachments=[]
  }

  function repaint() {
    clear()
    const {ctab,paper,options}=render
    const {molecule,visibleAtoms,visibleBonds}=ctab
    visibleAtoms.forEach(({a,label,color})=>{
      if (a.label!=='R#'||!/^R\d+$/.test(label?.text)||a.neighbors.length!==1) return
      if (allowed&&!allowed.has(label.text)) return
      const terminal=molecule.halfBonds.get(a.neighbors[0])
      const other=molecule.halfBonds.get(terminal?.contra)
      if (!terminal?.p||!other?.p||!visibleBonds.has(terminal.bid)) return
      const neighbor=molecule.atoms.get(terminal.end)
      if (neighbor?.label==='R#'&&neighbor.neighbors.length>1) return
      const wave=attachmentWave(other.p,terminal.p)
      if (!wave||!label.path?.node?.isConnected) return

      // Only change the rendered symbol. Ketcher keeps the numbered R-group atom.
      const mark=paper.path(wave).attr({stroke:color||'#000000','stroke-width':options.lineWidth,'stroke-linecap':'round'})
      if (options.offset) mark.translate(options.offset.x,options.offset.y)
      mark.node.setAttribute('data-fragment-attachment',label.text)
      mark.node.setAttribute('pointer-events','none')
      label.path.node.style.visibility='hidden'
      attachments.push({label:label.path.node,mark})
    })
  }

  render.update=function (...args) {
    update.apply(this,args)
    repaint()
  }
  repaint()
  return ()=>{
    render.update=update
    clear()
  }
}

function UnassignedScan({ scan, inclusion, canChoose, include, onInclude, busy }) {
  if (!scan && !inclusion) return null
  const ids = inclusion?.include_ids || scan.eligible_ids
  const reasons = new Map()
  for (const {id,reason} of scan?.pending || []) {
    if (!reasons.has(reason)) reasons.set(reason, [])
    reasons.get(reason).push(id)
  }
  return <>
    {scan?.total>0 && <span>本批有 {scan.total} 条未归组，其他组的分子不会移入本组。</span>}
    {ids.length>0 && <details>
      <summary>可补入的编号（{ids.length}）</summary>
      {ids.join('、')}
    </details>}
    {reasons.size>0 && <details>
      <summary>暂不补入的编号及原因（{scan.pending.length}）</summary>
      {[...reasons].map(([reason,items])=><div key={reason}>{items.join('、')} · {reason}</div>)}
    </details>}
    {scan?.note && <span className="core-loss">{scan.note}</span>}
    {inclusion && canChoose && <label className="check-inline">
      <input type="checkbox" disabled={busy} checked={include} onChange={event=>onInclude(event.target.checked)}/>
      同时补入 {ids.length} 条未归组分子
    </label>}
  </>
}

function CutPositions({options, selected, busy, onChoose}) {
  return <div role="group" aria-label="预览不同拆分位置">
    <p>选择切分位置后会重新检查全部分子影响。暂不选择时，多种拆分方式都能还原的分子留待核对。</p>
    <div className="core-options">
      {options.map(option=>{
        const active = option.id===selected
        return <button type="button" key={option.id} className={'position-strategy-card'+(active?' selected':'')}
          aria-label={option.title} aria-pressed={active} disabled={busy} onClick={()=>{if (!active) onChoose(option.id)}}>
          <div className="position-strategy-head">
            <strong>{option.title}</strong>
            <span className="chip">{active?'已选择':'可预览'} · 匹配 {option.matching} 条</span>
          </div>
          <small className="muted">{option.description}</small>
          <div className="linked-r-split-preview position-multi-preview">
            {[['靠近骨架',option.sample_near],['外侧基团',option.sample_far]].map(([label,samples])=>
              <div key={label}>
                <small>{label}示例</small>
                <Mol smiles={samples[0]} compact monochrome substituent alt={label+'示例'}/>
              </div>)}
          </div>
        </button>
      })}
    </div>
    {selected&&<button type="button" className="text-button" disabled={busy} onClick={()=>onChoose(null)}>取消选择，暂不切分</button>}
  </div>
}

function CoreDecision({ plan, busy, error, onBack, onApply, onPosition }) {
  const [includePreview, setIncludePreview] = useState(null)
  const [authorized,setAuthorized]=useState(null)
  const include = includePreview===plan.preview_id
  const inclusion = plan.include_unassigned
  const current = inclusion && (include || plan.strict.unchanged) ? 'include_unassigned' : 'strict'
  return <DecisionDialog title="核对母核变化" busy={busy} pending="正在处理母核改动…" onBack={onBack}>
    <p>{plan.strict.retry ? '重算的是已保存的通式，未使用画布上未保存的修改。' : '当前版本尚未修改。'}
      保存后会同步更新通式和权利要求草稿。</p>
    {!!plan.strict.position_choices?.length && plan.replacement &&
      <CutPositions options={plan.strict.position_choices} selected={plan.strict.selected_position} busy={busy} onChoose={onPosition}/>}
    <div className="core-options">
      {[current,'alternative'].map(choice => {
        const item = plan[choice]
        if (!item) return null
        const alt = choice === 'alternative'
        const label = alt ? '备选 · 补回连接位 R'+item.port : item.retry ? '沿用已保存的图' : '按当前画法'
        const action = choice === 'include_unassigned' ? `确认补入 ${item.include_ids.length} 条并保存`
          : alt ? '确认改图并保存备选' : item.retry ? '保存重算结果'
          : plan.strict.selected_position ? '按此拆分方式保存' : '按画布保存待核对稿'
        return <section key={alt?'alternative':'strict'}>
          <strong>{label}</strong>
          <Mol smiles={item.core} xSites={item.x_sites} monochrome alt={label}/>
          {!alt && <UnassignedScan scan={plan.strict.unassigned_scan} inclusion={inclusion}
            canChoose={!plan.strict.unchanged} include={include} busy={busy}
            onInclude={checked=>setIncludePreview(checked?plan.preview_id:null)}/>}
          <SaveImpact item={item}/>
          {alt && <span>将原来连接 {item.removed.map(n=>'R'+n).join('、')} 的部分移入取代基。请确认新增位置。</span>}
          {item.can_request_chain&&<label><input type="checkbox" checked={authorized===plan.preview_id+choice}
            onChange={e=>setAuthorized(e.target.checked?plan.preview_id+choice:null)}/> 我已获授权，同意本次保存后将原分子和切分示例发给外部 WorkBuddy 辅助归属。</label>}
          {!item.unchanged&&<button type="button" className="button secondary" disabled={busy || planBlocked(item)} onClick={()=>onApply(choice,item.can_request_chain&&authorized===plan.preview_id+choice)}>
            {action}</button>}
        </section>
      })}
    </div>
    {error && <p role="alert" className="field-error">{error}</p>}
    <button type="button" className="button primary" autoFocus disabled={busy} onClick={onBack}>返回画布</button>
  </DecisionDialog>
}

export default function StructureEditor({ value, previewCore, retrySavedCore, onSave, onClose, title = 'Ketcher 结构编辑',
                                          hint, submitLabel = '使用此结构', direct = false, cdxmlUrl,
                                          formulaXSites: initialXSites = null, batchChoices, representativeId,
                                          batchPins = [], lockGroup = null, lockChoices,
                                          fragmentSites = null, fragmentConnectionNote, splitConfig = null,
                                          outputMolfile = false, formulaInput = false, initialMode = 'replace', canvasDraft }) {
  const instance = useRef(null)
  const shellRef = useRef(null)
  const canvasVersion = useRef(0)
  const customPortsRef = useRef(new Map())
  const scaffoldXCleanupRef = useRef(null)
  const isBatch = batchChoices !== undefined
  const [choices, setChoices] = useState(batchChoices)
  const [pins, setPins] = useState(batchPins)
  const [draftStatus,setDraftStatus] = useState('')
  const draftVersion = useRef(0)
  const draftSettings = useRef({choices,pins,version:0})
  const formulaXSites = isBatch ? Object.keys(choices).length : initialXSites
  const xCountRef = useRef(formulaXSites || 0)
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
  const suggestedLabels = splitSite ? [1, 2, 3, 4].filter(n => n !== splitSite).slice(0, 2).map(n => `R${n}`).join('、') : 'R1、R2'
  const backToCanvas = () => { setCorePlan(null); setError('') }
  const close = () => {
    if (saving || matching || selecting) return
    if (imagePending) imagePending.stop()
    if (tree) { setTree(null); return }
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
    return showFragmentAttachments(instance.current.editor.render, mode==='split' ? fragmentSites : null)
  },[ready,isFragment,fragmentSites,mode])

  useEffect(() => {
    const ketcher = instance.current
    if (!ready || !ketcher) return
    const clearPreview = () => {
      canvasVersion.current++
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
      clearTimeout(timer)
      const sequence=++draftVersion.current
      setDraftStatus('改动尚未试算 · 正在暂存…')
      timer=setTimeout(async()=>{
        const fresh=()=>active&&sequence===draftVersion.current
        try{
          const molfile=await exportMolfileWithAliases(ketcher,customPortsRef.current)
          if(!fresh())return
          if(!molfile||!ketcher.editor.struct().atoms.size)throw new Error('empty')
          await api(canvasDraft.path,{method:'PUT',body:{editor:canvasDraft.editor,sequence,
            expected_head:canvasDraft.head,molfile,choices,pins}})
          if(fresh())setDraftStatus('已暂存到我的方案 · 尚未试算')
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
      if (representativeId && !version) body.reference = value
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
    if (elements) xCountRef.current = number
    ketcher.editor.update(action)
    if (elements) setChoices({...choices,['X'+number]:elements})
    setCustomVarNotice(`已将选中骨架原子标为 X${number}`)
  }

  function removeLastX(number) {
    const editor = instance.current?.editor
    if (!editor || !isBatch || number!==formulaXSites) return
    setError('')
    editor.struct().atoms.forEach((atom,aid)=>{
      if (isScaffoldXAtom(atom,number) && atom.aam===number) {
        editor.update(fromAtomsAttrs(editor.render.ctab,aid,{aam:0},false))
      }
    })
    const next = {...choices}
    delete next['X'+number]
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
    let duplicateFound = false
    let portInUseByOther = false
    const rMatch = label.match(/^R([1-9]\d*)$/)
    const rNum = rMatch ? Number(rMatch[1]) : 0
    ketcher.editor.struct().atoms.forEach((other, otherId) => {
      if (otherId === aid) return
      const otherAlias = (other.alias || '').trim()
      const otherPseudo = other.isPseudo?.() ? (other.label || '').trim() : ''
      const otherR = other.label === 'R#' && other.rglabel ? rGroupNumberFromMask(other.rglabel) : 0
      const otherDisplay = otherAlias || otherPseudo || (otherR ? `R${otherR}` : '')
      if (otherDisplay === label) duplicateFound = true
      const otherPort = customPortsRef.current.get(otherId) || otherR || (other.aam > CUSTOM_SITE_AAM_OFFSET ? other.aam - CUSTOM_SITE_AAM_OFFSET : 0)
      if (rNum > 0 && otherPort === rNum) portInUseByOther = true
    })
    if (duplicateFound) {
      setError(`画布中已存在变量 ${label}，请换用其他名称或先修改原 ${label}。`)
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
    setCustomVarNotice(`已将选中位置设为 ${label}`)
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

  async function save() {
    if (!ready || saving || previewing || corePlan || selection) return
    if (!isBatch && pins.length) {
      setError('请先点「固定选中骨架并另存版本」，或取消待锁定的选区。如需同时修改结构和锁定，请使用「自定义通式并批量拆分」。')
      return
    }
    const version=canvasVersion.current
    setSaving(true); setError('')
    try {
      const structure = useMolfile
        ? await exportMolfileWithAliases(instance.current, customPortsRef.current)
        : await instance.current.getSmiles()
      checkCanvas(version)
      if (!structure) { setError('请先绘制结构。'); return }
      if (mode === 'split' && canSplit) {
        await splitConfig.onApplySplit(structure, displayMode, ()=>checkCanvas(version))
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
        await onSave(isBatch ? {smiles:result.smiles,choices,pins} : result?.smiles ?? structure, ()=>checkCanvas(version))
      }
    } catch (error) {
      if (error.name!=='AbortError') setError(error.message || '无法保存当前结构，请检查连接位置。')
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
  return <Modal title={title} pending={pending} onClose={close} wide captureEscape adjustable>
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
          {canChoose ? <SelectionTools representativeId={representativeId} count={formulaXSites} canMerge={isBatch}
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
          {isBatch&&<AtomChoices choices={choices} onAdd={applyScaffoldX} onRemove={removeLastX}/>}
          {mode==='split'&&canSplit&&<>
            <p>保留 R{splitSite} 的波浪线端，用左侧 R-Group 工具在切口增加子 R 位，可选 {suggestedLabels} 等。保存后批量拆分同组片段。</p>
            {!splitConfig.nested&&<Field label="多子位点写法">
              <select value={displayMode} disabled={saving||previewing}
                onChange={event=>{setDisplayMode(event.target.value); setSplitPreview(null)}}>
                <option value="independent">按子位点分别列举（专利常规写法）</option>
                <option value="paired">按实际配对组合列举</option>
              </select>
            </Field>}
          </>}
          <p>{canChoose ? '框选连接链或整环，点 L 或环A。选单个原子可直接改名。'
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
          <div className="custom-var-presets">
            <strong>常用标签</strong>
            <div className="chips">
              {varPresets.map(preset=><button type="button" key={preset} className="chip" disabled={!ready||saving||previewing}
                onClick={()=>{
                  setCustomVarInput(preset)
                  const count = instance.current?.editor?.selection()?.atoms?.length
                  if (count===1 || (canChoose&&count)) applyCustomVar(preset)
                }}>{preset}</button>)}
            </div>
          </div>
          {isFormula && <div className="custom-var-presets chain-length-controls">
            <strong>碳链长度（如 C1-C6）</strong>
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
          </div>}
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
    {corePlan && <CoreDecision plan={corePlan} busy={saving} error={error} onBack={backToCanvas}
      onApply={approveCore} onPosition={choosePosition}/>}
    <div className="modal-footer">
      {error&&<span className="field-error" role="alert">{error}</span>}
      {retrySavedCore&&<button type="button" className="button secondary" disabled={!ready||saving||previewing}
        onClick={retrySaved}>重算已保存的图</button>}
      {cdxmlUrl&&mode!=='split'&&<a className="button secondary" href={cdxmlUrl}>下载当前版本 CDXML</a>}
      <button type="button" className="button secondary" disabled={saving||previewing} onClick={close}>取消</button>
      {mode==='split'&&canSplit&&<button type="button" className="button secondary" disabled={!ready||saving||previewing}
        onClick={previewSplit}>{previewing?'正在匹配…':'预览拆分效果'}</button>}
      <button className="button primary" disabled={!ready||saving||previewing||!!selection} onClick={save}>
        {saving?(previewCore?'正在核对…':'正在保存…'):mode==='split'?'保存拆分方案':submitLabel}
      </button>
    </div>
  </Modal>
}

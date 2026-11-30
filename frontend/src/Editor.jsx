import React, { useEffect, useRef, useState } from 'react'
import { Editor } from 'ketcher-react'
import { StandaloneStructServiceProvider } from 'ketcher-standalone'
import 'ketcher-react/dist/index.css'
import { Field, Modal, Mol } from './common'

const provider = new StandaloneStructServiceProvider()

function showXLabels(paper, count) {
  const drawText = paper.text.bind(paper)
  // Change the drawing label before Ketcher measures it. The atom map stays numeric.
  paper.text = (x, y, text) => drawText(x, y, typeof text === 'string'
    ? text.replace(/(^|\n)\.(\d+)\.$/, (match, prefix, number) =>
      Number(number) >= 1 && Number(number) <= count ? `${prefix}X${number}` : match)
    : text)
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

export default function StructureEditor({ value, onSave, onClose, title = 'Ketcher 结构编辑',
                                          hint, submitLabel = '使用此结构', direct = false, cdxmlUrl,
                                          formulaXSites = null, fragmentSites = null, splitConfig = null,
                                          outputMolfile = false }) {
  const instance = useRef(null)
  const [ready, setReady] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [smilesInput, setSmilesInput] = useState(value || '')
  const [mode, setMode] = useState('replace')
  const [displayMode, setDisplayMode] = useState('independent')
  const [splitPreview, setSplitPreview] = useState(null)
  const [previewing, setPreviewing] = useState(false)
  const isFormula = formulaXSites !== null
  const isFragment = fragmentSites !== null
  const useMolfile = isFormula || isFragment || outputMolfile
  const canSplit = Boolean(splitConfig && isFragment && fragmentSites.length === 1)
  const splitSite = canSplit ? fragmentSites[0] : null
  const suggestedLabels = splitSite ? [1, 2, 3, 4].filter(n => n !== splitSite).slice(0, 2).map(n => `R${n}`).join('、') : 'R1、R2'
  const close = () => { if (!saving && !previewing) onClose() }

  useEffect(()=>{
    if (!ready||!isFragment||!instance.current) return
    return showFragmentAttachments(instance.current.editor.render, mode==='split' ? fragmentSites : null)
  },[ready,isFragment,fragmentSites,mode])

  useEffect(() => {
    const ketcher = instance.current
    if (!ready || !canSplit || !ketcher) return
    const clearPreview = () => setSplitPreview(null)
    ketcher.changeEvent.add(clearPreview)
    return () => ketcher.changeEvent.remove(clearPreview)
  }, [ready, canSplit])

  useEffect(() => {
    const ketcher = instance.current
    if (!ready || !formulaXSites || !ketcher) return

    function keepXLabels(action) {
      const operations = action?.operations || []
      const relabelled = new Set(operations.filter(op => op.data?.attribute === 'label').map(op => op.data.aid))
      const atoms = ketcher.editor.struct().atoms
      for (const {data, data2} of operations) {
        if (data?.attribute !== 'aam' || data2?.value !== 0 || !relabelled.has(data.aid)) continue
        const number = data.value
        const atom = atoms.get(data.aid)
        if (!atom || atom.aam || !(number > 0 && number <= formulaXSites)) continue
        // Change events supply the undo action. Preserve the X number in the atom and its redo operation.
        atom.aam = number
        data2.value = number
      }
    }

    ketcher.changeEvent.add(keepXLabels)
    return () => ketcher.changeEvent.remove(keepXLabels)
  }, [ready, formulaXSites])

  async function setMolecule(smiles) {
    if (!useMolfile) {
      await instance.current.setMolecule(smiles)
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
    try { await instance.current.setMolecule(molfile) }
    catch { throw new Error('SMILES 已解析，但画布无法载入转换后的结构。请检查变量标记和键型。') }
  }

  async function save() {
    if (saving || previewing) return
    setSaving(true); setError('')
    try {
      const structure = useMolfile ? await instance.current.getMolfile('v3000') : await instance.current.getSmiles()
      if (!structure) { setError('请先绘制结构。'); return }
      if (mode === 'split' && canSplit) {
        await splitConfig.onApplySplit(structure, displayMode)
        onClose()
      } else {
        await onSave(structure)
      }
    } catch (error) { setError(error.message || '无法保存当前结构，请检查连接位置。') }
    finally { setSaving(false) }
  }

  async function previewSplit() {
    if (saving || previewing || !canSplit) return
    setPreviewing(true); setError('')
    try {
      const structure = await instance.current.getMolfile('v3000')
      if (!structure) { setError('请先在画布上编辑拆分模板。'); return }
      setSplitPreview(await splitConfig.onPreviewSplit(structure, displayMode))
    } catch (error) {
      setSplitPreview(null)
      setError(error.message || '无法匹配当前模板，请检查骨架与新放置的 R 位。')
    } finally { setPreviewing(false) }
  }

  function switchMode(next) {
    if (saving || previewing) return
    setMode(next)
    setError('')
    setSplitPreview(null)
  }

  async function loadSmiles() {
    setReady(false); setError(''); setSplitPreview(null)
    try { await setMolecule(smilesInput.trim()) }
    catch (error) { setError(error.message || 'SMILES 无法载入画布，请检查输入。') }
    finally { setReady(true) }
  }

  const canvas = <div className="ketcher-shell">
    <Editor staticResourcesUrl="/ketcher/" structServiceProvider={provider}
      onError={event => setError(String(event?.message || event))}
      onInit={async ketcher => {
        instance.current = ketcher
        try {
          if (formulaXSites) showXLabels(ketcher.editor.render.paper, formulaXSites)
          if (value) await setMolecule(value)
        } catch { setError('初始结构加载失败，可以重新绘制或修改 SMILES 后载入。') }
        setReady(true)
      }}/>
  </div>

  return <Modal title={title} onClose={close} wide captureEscape adjustable>
    {canSplit&&<div className="chips editor-mode-tabs" role="tablist" aria-label="片段编辑方式">
      <button type="button" role="tab" className={'chip '+(mode==='replace'?'selected':'')} aria-selected={mode==='replace'}
        disabled={saving||previewing} onClick={()=>switchMode('replace')}>修改此片段</button>
      <button type="button" role="tab" className={'chip '+(mode==='split'?'selected':'')} aria-selected={mode==='split'}
        disabled={saving||previewing} onClick={()=>switchMode('split')}>拆分为子 R 位</button>
    </div>}
    {mode === 'split' && canSplit ? <div className="split-mode-guide">
      <p>把当前大片段拆成<strong>「共同骨架 + 1～4 个子 R 位」</strong>，系统会自动批量拆分同组中共享此骨架的全部 R{splitSite} 片段，并按专利层级写法生成草稿与 Word。</p>
      <p className="muted">操作方法：保留原来的波浪线连接端（R{splitSite}），删掉要提取的支链，用左侧「R-Group」工具在切口放上新 R 位（避开 R{splitSite}，可选 {suggestedLabels} 等）。系统会自动命名为 R{splitSite}a、R{splitSite}b…</p>
    </div> : hint&&<p className="drawing-hint">{hint}</p>}
    {isFormula&&value&&<details className="drawing-input formula-reference">
      <summary>对照编辑前的通式</summary>
      <Mol smiles={value} xSites={formulaXSites} monochrome alt="编辑前的通式结构图"/>
    </details>}
    {isFragment ? <div className="fragment-edit-workspace">
      <aside className="fragment-edit-reference" aria-label="正文片段对照">
        <h3>正文片段原图</h3>
        <Mol smiles={value} monochrome substituent alt="编辑前的片段结构图"/>
        <p>{fragmentSites.length>1
          ? `图中波浪线端自左至右依次连接 ${fragmentSites.map(site=>`R${site}`).join('、')}。`
          : `波浪线处接回 R${fragmentSites[0]}。`}</p>
        {mode==='split'&&canSplit&&<Field label="多子位点写法">
          <select aria-label="多子位点写法" value={displayMode} disabled={saving||previewing}
            onChange={event=>{setDisplayMode(event.target.value); setSplitPreview(null)}}>
            <option value="independent">按子位点分别列举（专利常规写法）</option>
            <option value="paired">按实际配对组合列举</option>
          </select>
        </Field>}
      </aside>
      {canvas}
    </div> : canvas}
    {mode==='split'&&splitPreview&&<section className="fragment-split-preview" aria-label="子 R 位拆分预览">
      <div className="split-preview-head">
        <strong>拆分匹配结果</strong>
        <span role="status">已匹配同组 {splitPreview.matched_count} / {splitPreview.total_site_fragments} 种 R{splitPreview.site} 片段（覆盖 {splitPreview.matched_molecule_count} 个分子）
          {splitPreview.unmatched_count>0?`，其余 ${splitPreview.unmatched_count} 种保留为具体基团`:''}。</span>
      </div>
      <div className="split-preview-grid">
        <div className="split-preview-card">
          <strong>R{splitPreview.site} 骨架（含 {splitPreview.variables.join('、')}）</strong>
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
    {formulaXSites>0&&<p className="drawing-hint">X 位标在基准原子旁。各位点允许的取值见草稿正文。</p>}
    {direct&&<details className="drawing-input">
      <summary>通过 SMILES 载入结构</summary>
      <p className="drawing-hint">R3 可写作 [*:3] 或 [R3]。请沿用原结构的 X 位原子映射编号。</p>
      <div className="input-action">
        <Field label="结构 SMILES"><input className="mono" maxLength={4000} value={smilesInput}
          onChange={event=>setSmilesInput(event.target.value)}/></Field>
        <button type="button" className="button secondary" disabled={!ready||saving||previewing||!smilesInput.trim()}
          onClick={loadSmiles}>载入画布</button>
      </div>
    </details>}
    <div className="modal-footer">
      {error&&<span className="field-error" role="alert">{error}</span>}
      {cdxmlUrl&&mode!=='split'&&<a className="button secondary" href={cdxmlUrl}>下载当前版本 CDXML</a>}
      <button type="button" className="button secondary" disabled={saving||previewing} onClick={close}>取消</button>
      {mode==='split'&&canSplit&&<button type="button" className="button secondary" disabled={!ready||saving||previewing}
        onClick={previewSplit}>{previewing?'正在匹配…':'预览拆分效果'}</button>}
      <button className="button primary" disabled={!ready||saving||previewing} onClick={save}>
        {saving?'正在保存…':mode==='split'?'保存拆分方案':submitLabel}
      </button>
    </div>
  </Modal>
}

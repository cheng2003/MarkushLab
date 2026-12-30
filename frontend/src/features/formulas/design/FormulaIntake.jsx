import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import {Download, FileInput} from 'lucide-react'
import { api, captureWorkspaceSession } from '../../../services/api'
import {Busy, Modal, Mol} from '../../../components/WorkbenchUi'
import {atomChoices, atomText} from '../../substituents/drawing/drawingInput'

const kinds={atom:'原子标签',length:'数量标签',ring:'环系标签',link:'连接基',multiple:'多端片段',substituent:'取代位'}

/** @param {{onRead:(file:File,pasted?:boolean)=>void,onChange:()=>void,busy:boolean,text:string,setText:(text:string)=>void,ticket:{current:number}}} props */
function Clipboard({ onRead, onChange, busy, text, setText, ticket }) {
  const mounted = useRef(false)
  useLayoutEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const [notice,setNotice]=useState('')
  async function pasteObject() {
    const validSession = captureWorkspaceSession()
    const generation = ++ticket.current
    const active = () => mounted.current && validSession() && generation === ticket.current
    setNotice('')
    try{
      const items=await navigator.clipboard.read()
      if (!active()) return
      for(const item of items){
        const type=item.types.find(t=>/(?:x-cdx(?:ml)?|chemdraw(?:\+xml)?|x-mdl-molfile)$/i.test(t))
        if(!type)continue
        const blob=await item.getType(type)
        if (!active()) return
        const ext=type.includes('molfile')?'mol':type.includes('xml')?'cdxml':'cdx'
        setText('');onRead(new File([blob], 'structure.' + ext), true);return
      }
      setNotice('浏览器没有提供结构对象。可直接粘贴结构文本或拖入 CDX 文件。')
    } catch {
      if (active()) setNotice('未能读取剪贴板。可粘贴文本或选择结构文件。')
    }
  }
  function paste(e) {
    if(busy||!e.clipboardData)return
    setNotice('')
    ticket.current++
    const clip=e.clipboardData
    const file=Array.from(clip.files).find(f=>/\.(cdx|cdxml|mol|smi|smiles)$/i.test(f.name))
    if(file){e.preventDefault();setText('');onRead(file);return}
    for(const type of ['chemical/x-cdxml','application/vnd.chemdraw+xml','chemical/x-mdl-molfile']){
      const raw=clip.getData(type)
      if(!raw)continue
      e.preventDefault()
      setText(raw)
      onRead(new File([raw], type.includes('molfile') ? 'paste.mol' : 'paste.cdxml'), true)
      return
    }
    if(!clip.getData('text/plain')&&Array.from(clip.types).some(t=>t.startsWith('image/')))
      setNotice('剪贴板中只有图片，请导入 CDX、CDXML 或 MOL 文件。')
  }
  return <div className="ws-clipboard">
    <textarea onPaste={paste} value={text} onChange={e=>{setNotice('');setText(e.target.value);onChange()}} disabled={busy}
      aria-label="粘贴通式文本" placeholder="粘贴 ChemDraw SMILES、MOL 或 CDXML 文本" rows={4}/>
    {navigator.clipboard?.read&&<button type="button" className="text-button" disabled={busy} onClick={pasteObject}>从剪贴板读取结构对象</button>}
    {notice&&<small role="status">{notice}</small>}
  </div>
}

// An explicitly reopened import has its own form. Do not replace the user's
// original File, unsent instructions or draft settings in the mounted form.
/** @param {{drawing:any,locked:boolean,open:boolean,setOpen:(open:boolean)=>void,library:{path:string,refresh:()=>void},initial?:{preview:any,text:string,name:string}}} props */
export function FormulaIntake({ drawing, locked, open, setOpen, library, initial }) {
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [preview, setPreview] = useState(initial?.preview ?? null)
  const [stored, setStored] = useState(initial ? 'reopened' : '')
  const [changed,setChanged]=useState(false)
  const [focus,setFocus]=useState(null)
  const [siteModes,setSiteModes]=useState({})
  const [resolved,setResolved]=useState(null)
  const [problem,setProblem]=useState('')
  const [text, setText] = useState(initial?.text ?? '')
  const [source, setSource] = useState(/** @type {File | null} */ (null))
  const [atoms, setAtoms] = useState(atomText(initial?.preview.atom_choices || {}))
  const [ignoreMaps,setIgnoreMaps]=useState(false)
  const [instruction,setInstruction]=useState('')
  const input=useRef()
  const advanced = useRef(/** @type {HTMLDetailsElement | null} */ (null))
  const restoreAdvanced = useRef(false)
  const clipboardTicket = useRef(0)
  const pastedObject = useRef(false)
  useEffect(() => {
    if (open && restoreAdvanced.current && advanced.current) {
      advanced.current.open = true
      restoreAdvanced.current = false
    }
  }, [open])
  useEffect(() => {
    if (open && initial?.preview.ignored_maps?.length && advanced.current) advanced.current.open = true
  }, [initial, open])
  const chosen=Object.values(siteModes).filter(s=>s.mode)
  const active=preview?.sites.find(s=>s.index===focus)
  const settings=siteModes[active?.port]||{mode:'',low:0,high:3}
  function changeSite(patch){
    setResolved(null);setProblem('')
    setSiteModes({...siteModes,[active.port]:{...settings,port:active.port,...patch}})
  }
  async function resolve(){
    setBusy(true);setProblem('')
    try{setResolved(await api('/workspace/formula/resolve',{method:'POST',body:{
      core:preview.core,atom_choices:preview.atom_choices,sites:chosen,
    }}))}
    catch(e){setProblem(e.message)}
    finally{setBusy(false)}
  }
  function reset() {
    clipboardTicket.current++
    if (preview) setChanged(true)
    setSiteModes({})
    setResolved(null)
    setProblem('')
    setPreview(null)
    setError('')
    setFocus(null)
    setIgnoreMaps(false)
  }
  function clear() {
    reset();setChanged(false);setSource(null);setText('');setAtoms('');setInstruction('')
  }
  /** @param {File | undefined} file */
  function loadFile(file, pasted = false) {
    if(!file||busy)return
    pastedObject.current = pasted
    setSource(file);setText('')
    read(file, pasted)
  }
  function inspect() {
    const ext=/^\s*<(?:\?xml|CDXML)/i.test(text)?'cdxml':/M  END/.test(text)?'mol':'smi'
    read(source || new File([text], 'clipboard.' + ext), !source || pastedObject.current)
  }
  /** @param {File} file */
  async function read(file, pasted = false) {
    if(!file||busy) return
    reset()
    setBusy(true)
    try {
      if(file.size>1024*1024) throw new Error('结构文件不能超过 1 MB。')
      const body=new FormData()
      body.append('file',file)
      const choices=atomChoices(atoms)
      if(choices)body.append('atom_choices',JSON.stringify(choices))
      if (pasted) body.append('pasted', 'true')
      const result = await api(library.path || '/workspace/formula', { method: 'POST', body })
      const data = library.path ? result.preview : result
      if(choices&&atomText(choices)!==atomText(data.atom_choices||{}))
        throw new Error('未能完整读取 X 位取值，请检查通式和服务版本。')
      setStored(!library.path ? '' : result.saved ? 'saved' : 'failed')
      if (result.saved) library.refresh()
      setPreview(data)
      if(data.ignored_maps?.length&&advanced.current)advanced.current.open=true
      setFocus(data.sites.find(s=>s.configurable&&['atom','length'].includes(s.kind))?.index??null)
    } catch(e) {setError(e.message)}
    finally {setBusy(false)}
  }
  const unconfirmed=!!preview?.ignored_maps?.length&&!ignoreMaps
  const blocked=locked||unconfirmed||!!chosen.length&&!resolved
  function accept(match) {
    if(blocked)return
    const formula={...(resolved||{core:preview.core,x_sites:preview.x_sites,atom_choices:preview.atom_choices}),
      instruction:instruction.trim()}
    if(match==='sites'){
      const expanded = advanced.current?.open
      drawing.current.openFormula({
        ...formula,
        pickPositions: true,
        onCancelPositions: () => {
          restoreAdvanced.current = !!expanded
          setOpen(true)
        },
      })
      setOpen(false)
    }else if(match){
      drawing.current.openFormula(formula,true)
      setOpen(false)
    }else{
      // Keep the original file, its site decisions and preferences until the
      // canvas either submits its own structure or returns to this intake.
      setOpen(false)
      drawing.current.openCanvas(null,formula,[],()=>setOpen(true))
    }
  }
  if(!open)return null
  return <Modal wide title="载入已有通式" pending={busy} onClose={()=>{if(!busy)setOpen(false)}}>
      <div className="ws-intake">
        <section><h3>从 ChemDraw 或文件载入</h3>
          <input ref={input} hidden aria-label="选择通式文件" type="file" accept=".cdx,.cdxml,.mol,.smi,.smiles,.txt"
            onChange={e=>{loadFile(e.target.files[0]);e.target.value=''}}/>
          <button className="ws-file" disabled={busy} onClick={()=>input.current.click()}
            onDragOver={e=>e.preventDefault()} onDrop={e=>{
              e.preventDefault()
              if(e.dataTransfer.files.length!==1){reset();setError('请一次拖入一张通式。');return}
              loadFile(e.dataTransfer.files[0])
            }}>
            <FileInput/><strong>{source?.name||'选择或拖入一张通式'}</strong><span>CDX · CDXML · MOL · SMILES，最大 1 MB</span>
          </button>
          {(source||text||instruction||atoms)&&<button type="button" className="text-button" disabled={busy} onClick={clear}>清空本次输入</button>}
          {preview && stored === 'reopened' && <small>已载入「{initial?.name}」的识别结果</small>}
          {preview && stored === 'saved' && (
            <small role="status">已自动保存到本批「最近导入」，仅自己可见。</small>
          )}
          {preview && stored === 'failed' && (
            <p className="v2-warn" role="alert">
              通式已识别，但未能保存到最近导入。离开前请重试。
              <button type="button" className="text-button" disabled={busy} onClick={inspect}>
                重试保存
              </button>
            </p>
          )}
          <Clipboard
            ticket={clipboardTicket}
            onRead={loadFile}
            onChange={() => {
              setSource(null)
              reset()
            }}
            {...{ busy, text, setText }}
          />
          <details className="ws-advanced" ref={advanced}>
            <summary>高级设置 · X 位取值与拆分要求</summary>
            <label>X 位取值
              <input className="mono" disabled={busy} maxLength={250} value={atoms} placeholder="X1=CH/N；X2=O/S"
                onChange={e=>{setAtoms(e.target.value);reset()}}/>
            </label>
            <small>有明确原子映射的通式可在这里定义 X 位。普通映射号不会自动成为变量。</small>
            <label>拆分要求（选填）
              <input disabled={busy} value={instruction} maxLength={300} onChange={e=>setInstruction(e.target.value)}/>
            </label>
          </details>
          {!preview&&<button className="button secondary" disabled={busy||(!text.trim()&&!source)} onClick={inspect}>识别并预览</button>}
        </section>
        <section className="ws-proof">
          <h3>核对结构和连接端</h3>
          {busy?<Busy>正在解析结构…</Busy>:error?<p className="field-error" role="alert">{error}</p>:preview?
            <><div className="ws-site-map"><img src={'data:image/svg+xml;base64,'+preview.diagram} alt="导入的通式预览"/>
                {preview.sites.map(site=><button key={site.port} type="button" aria-label={'定位变量 '+site.label}
                  aria-pressed={focus===site.index} onClick={()=>setFocus(site.index)} style={{left:site.x+'%',top:site.y+'%'}}/>)}</div>
              {preview.atom_choices&&<b>已指定 {atomText(preview.atom_choices)}</b>}
              <div className="ws-buttons">{preview.sites.map(site=><button key={site.port} className="ws-pill"
                aria-pressed={focus===site.index} onClick={()=>setFocus(focus===site.index?null:site.index)}>
                {site.label}</button>)}</div>
              {active&&<div className="ws-config">
                <strong>{active.label} · {kinds[active.kind]} · {active.bonds} 个连接端</strong>
                {!!active.neighbors.length&&<small>直接相连的变量 · {active.neighbors.join('、')}</small>}
                <label>{active.label} 的含义
                  <select aria-label="变量含义" value={settings.mode} onChange={e=>changeSite({mode:e.target.value})}>
                    <option value="">保留原片段标签</option>
                    <option value="rename">修改图中标签</option>
                    {active.configurable&&(active.terminal?<option value="terminal">末端双键 O / S</option>:
                    <>
                      {active.ring&&<option value="aromatic">芳香环内 CH / N</option>}
                      {active.two_singles&&<option value="hetero">两个单键之间的 O / S</option>}
                      {!active.ring&&active.two_singles&&<option value="length">亚甲基重复次数</option>}
                    </>)}
                  </select>
                </label>
                {settings.mode==='rename'&&<label>新变量名<input value={settings.label||''} maxLength={12}
                  onChange={e=>changeSite({label:e.target.value})}/></label>}
                {settings.mode==='length'&&<div className="ws-buttons">
                  <label>最少<input type="number" value={settings.low} min="0" max="20" onChange={e=>changeSite({low:Number(e.target.value)})}/></label>
                  <label>最多<input type="number" value={settings.high} min="1" max="20" onChange={e=>changeSite({high:Number(e.target.value)})}/></label>
                  <small>0 表示两端直接相连。</small>
                </div>}
              </div>}
              {chosen.length>0&&<button className="button secondary small" onClick={resolve}>核验 {chosen.length} 处变量设置</button>}
              {problem&&<p className="field-error" role="alert">{problem}</p>}
              {resolved&&<div className="ws-config">
                <b>匹配时采用下图</b>
                <p>{resolved.mapped.map(m=>m.original+' → '+m.label+(m.mode==='aromatic'?'（CH / N）':['hetero','terminal'].includes(m.mode)?'（O / S）':'')).join('，')}</p>
                <Mol compact smiles={resolved.core} xSites={resolved.x_sites} alt="变量定义后的通式"/>
              </div>}
              <small>原图共 {preview.sites.length+(preview.x_sites||0)} 个变量标签{preview.stereo>0&&' · '+preview.stereo+' 处潜在立体信息'}{preview.unspecified>0&&' · '+preview.unspecified+' 处未指定'}</small>
              {preview.warnings.map(t=><p key={t} className="v2-warn">{t}</p>)}
              {!!preview.ignored_maps?.length&&<label className="check-inline"><input type="checkbox" checked={ignoreMaps}
                onChange={e=>setIgnoreMaps(e.target.checked)}/>将映射号 {preview.ignored_maps.join('、')} 仅作为编号，不设置 X 位</label>}
              <div className="ws-buttons">
                <button className="button secondary" disabled={blocked} onClick={()=>accept(false)}>先修改通式</button>
                <button className="button secondary" disabled={blocked} onClick={()=>accept('sites')}>设置可变连接位点</button>
                <button className="button primary" disabled={blocked} onClick={()=>accept(true)}>预览匹配结果</button>
              </div>
            </>:changed&&<p role="status">输入已修改，请重新识别并预览。</p>}
        </section>
      </div>
    </Modal>
}

export function HistoryPicker({workspace,onUse,onClose}) {
  const {root,state:{batch,version}}=workspace
  const [versions,setVersions]=useState([])
  const [selected,setSelected]=useState('')
  const [detail,setDetail]=useState(null)
  const [error,setError]=useState('')
  const active=version?.revision.id
  useEffect(()=>{
    const controller=new AbortController()
    const {signal}=controller
    api(root,{signal}).then(data=>{
      if(signal.aborted) return
      const list=data.versions.map((v,i)=>({...v,number:data.versions.length-i}))
        .filter(v=>v.stage===1&&v.batch_id===batch.id)
      setVersions(list)
      setSelected(list.find(v=>v.id!==active)?.id||active||'')
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[root,batch.id,active])
  useEffect(()=>{
    if(!selected) return
    const controller=new AbortController()
    const {signal}=controller
    setDetail(null)
    api(root+'/revisions/'+selected,{signal}).then(data=>{
      if(signal.aborted)return
      if(data.revision.batch_id!==batch.id||data.revision.id!==selected)throw new Error('历史版本与当前输入不一致。')
      setDetail(data.revision)
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[selected,root,batch.id])
  if(!active) return null
  return <Modal wide title="本批历史通式" onClose={onClose}>
      <div className="ws-history">
        {error&&<p role="alert" className="field-error">{error}</p>}
        {!!versions.length&&<select aria-label="选择历史版本" value={selected}
          onChange={e=>{
            if(e.target.value===selected)return
            setError('');setSelected(e.target.value)
          }}>
          {versions.map(v=><option key={v.id} value={v.id}>{v.id===active?'当前稿 · ':''}第 {v.number} 版 · {v.title} · {new Date(v.created*1000).toLocaleString('zh-CN')}</option>)}
        </select>}
        {detail?.id===selected?<><p>{detail.data.reason}</p><div className="ws-figures">
          {detail.data.groups.map(group=><section key={group.name}>
            <strong>{group.name}</strong>
            <Mol smiles={group.core} xSites={group.x_sites||Number(!!group.x1)}/>
            <div className="ws-buttons">
              <a className="button secondary small" href={'/api/structure/cdxml?'+new URLSearchParams({
                smiles:group.core,x_sites:String(group.x_sites||Number(!!group.x1))})}><Download size={14}/>CDXML</a>
              {onUse&&<button className="button secondary small" disabled={!!version.revision.reviewed_at}
                onClick={()=>{onClose();onUse(group)}}>仅载入此图</button>}
            </div>
          </section>)}
        </div>
        {active!==selected&&<button className="button secondary" onClick={()=>workspace.open('approval',selected)}>查看整稿</button>}</>:!error&&<Busy>正在读取历史版本…</Busy>}
      </div>
    </Modal>
}

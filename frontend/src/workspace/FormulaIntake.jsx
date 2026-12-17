import React,{useEffect,useRef,useState} from 'react'
import {Download, FileInput, History} from 'lucide-react'
import {api} from '../api'
import {Busy, Modal, Mol} from '../common'

function Clipboard({onRead,onChange,busy}) {
  const [text,setText]=useState('')
  function read() {
    const ext=/^\s*<(?:\?xml|CDXML)/i.test(text)?'cdxml':/M  END/.test(text)?'mol':'smi'
    onRead(new File([text],'clipboard.'+ext))
  }
  return <div className="ws-clipboard">
    <textarea value={text} onChange={e=>{setText(e.target.value);onChange()}} disabled={busy}
      aria-label="粘贴通式文本" placeholder="粘贴 ChemDraw SMILES、MOL 或 CDXML 文本" rows={4}/>
    <small>如果剪贴板里只有图片或 ChemDraw 对象，请另存为 CDX、CDXML 或 MOL 文件后打开。</small>
    <button className="button secondary" disabled={busy||!text.trim()} onClick={read}>识别并预览</button>
  </div>
}

export function FormulaIntake({drawing,locked}) {
  const [open,setOpen]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [preview,setPreview]=useState(null)
  const [focus,setFocus]=useState(null)
  const input=useRef()
  function reset() {setPreview(null);setError('');setFocus(null)}
  async function read(file) {
    if(!file||busy) return
    reset()
    setBusy(true)
    try {
      if(file.size>1024*1024) throw new Error('结构文件不能超过 1 MB。')
      const body=new FormData()
      body.append('file',file)
      setPreview(await api('/workspace/formula',{method:'POST',body}))
    } catch(e) {setError(e.message)}
    finally {setBusy(false)}
  }
  function accept(match) {
    if(match)drawing.current.openFormula({core:preview.core},true)
    else drawing.current.openCanvas(null,{core:preview.core})
    setOpen(false)
    reset()
  }
  return <>
    <button className="button primary" disabled={locked} onClick={()=>{reset();setOpen(true)}}>
      <FileInput size={16}/>导入或粘贴通式</button>
    {open&&<Modal wide title="载入已有通式" pending={busy} onClose={()=>{if(!busy)setOpen(false)}}>
      <div className="ws-intake">
        <section><h3>从 ChemDraw 或文件载入</h3>
          <input ref={input} hidden aria-label="选择通式文件" type="file" accept=".cdx,.cdxml,.mol,.smi,.smiles,.txt"
            onChange={e=>{read(e.target.files[0]);e.target.value=''}}/>
          <button className="ws-file" disabled={busy} onClick={()=>input.current.click()}
            onDragOver={e=>e.preventDefault()} onDrop={e=>{
              e.preventDefault()
              if(e.dataTransfer.files.length!==1){reset();setError('请一次拖入一张通式。');return}
              read(e.dataTransfer.files[0])
            }}>
            <FileInput/><strong>选择或拖入一张通式</strong><span>CDX · CDXML · MOL · SMILES，最大 1 MB</span>
          </button>
          <Clipboard onRead={read} onChange={reset} busy={busy}/>
        </section>
        <section className="ws-proof">
          <h3>核对结构和连接端</h3>
          {busy?<Busy>正在解析结构…</Busy>:error?<p className="field-error" role="alert">{error}</p>:preview?
            <><Mol smiles={preview.core} atoms={focus!==null?[focus]:null} alt="导入的通式预览"/>
              <div className="ws-buttons">{preview.sites.map(site=><button key={site.port} className="ws-pill"
                aria-pressed={focus===site.index} onClick={()=>setFocus(focus===site.index?null:site.index)}>
                {site.label} · {site.bonds} 个连接端{site.linked?' · 相连':''}</button>)}</div>
              <small>共 {preview.sites.length} 个取代位 · {preview.stereo} 处潜在立体信息 · {preview.unspecified} 处未指定</small>
              {preview.warnings.map(t=><p key={t} className="v2-warn">{t}</p>)}
              <div className="ws-buttons">
                <button className="button secondary" disabled={locked} onClick={()=>accept(false)}>先修改通式</button>
                <button className="button primary" disabled={locked} onClick={()=>accept(true)}>确认通式并匹配整批</button>
              </div>
            </>:<p>选择文件或粘贴结构表达式后，在这里检查变量与立体信息。确认前不会启动匹配。</p>}
        </section>
      </div>
    </Modal>}
  </>
}

export function HistoryPicker({workspace,onUse,disabled}) {
  const {root,state:{batch,version},refresh}=workspace
  const [open,setOpen]=useState(false)
  const [versions,setVersions]=useState([])
  const [selected,setSelected]=useState('')
  const [detail,setDetail]=useState(null)
  const [error,setError]=useState('')
  const [confirm,setConfirm]=useState(false)
  const [busy,setBusy]=useState(false)
  const active=version?.revision.id
  useEffect(()=>{
    if(!open) return
    const controller=new AbortController()
    const {signal}=controller
    api(root,{signal}).then(data=>{
      if(signal.aborted) return
      const list=data.versions.filter(v=>v.stage===1&&v.batch_id===batch.id)
      setVersions(list)
      setSelected(list.find(v=>v.id!==active)?.id||active||'')
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[open,root,batch.id,active])
  useEffect(()=>{
    if(!selected||!open) return
    const controller=new AbortController()
    const {signal}=controller
    setDetail(null)
    setConfirm(false)
    api(root+'/revisions/'+selected,{signal}).then(data=>{
      if(signal.aborted)return
      if(data.revision.batch_id!==batch.id||data.revision.id!==selected)throw new Error('历史版本与当前输入不一致。')
      setDetail(data.revision)
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[selected,open,root,batch.id])
  async function restore() {
    setBusy(true)
    try {
      await api(root+'/revisions/'+selected+'/restore?expected_head='+active,{method:'POST'})
      setOpen(false)
      await refresh('check')
    } catch(e) {setError(e.message)}
    finally {setBusy(false)}
  }
  if(!active) return null
  return <>
    <button className="button secondary small" disabled={disabled} onClick={()=>{
      setError('');setVersions([]);setSelected('');setDetail(null);setOpen(true)
    }}><History size={15}/>历史版本</button>
    {open&&<Modal wide title="本批历史版本" pending={busy} onClose={()=>{if(!busy)setOpen(false)}}>
      <div className="ws-history">
        {error&&<p role="alert" className="field-error">{error}</p>}
        {!!versions.length&&<select aria-label="选择历史版本" disabled={busy} value={selected}
          onChange={e=>{
            if(e.target.value===selected)return
            setConfirm(false);setError('');setSelected(e.target.value)
          }}>
          {versions.map(v=><option key={v.id} value={v.id}>{v.id===active?'当前稿 · ':''}{v.id.slice(0,8)} · {v.title} · {new Date(v.created*1000).toLocaleString('zh-CN')}</option>)}
        </select>}
        {detail?.id===selected?<><p>{detail.data.reason}</p><div className="ws-figures">
          {detail.data.groups.map(group=><section key={group.name}>
            <strong>{group.name}</strong>
            <Mol smiles={group.core} xSites={group.x_sites||Number(!!group.x1)}/>
            <div className="ws-buttons">
              <a className="button secondary small" href={'/api/structure/cdxml?'+new URLSearchParams({
                smiles:group.core,x_sites:String(group.x_sites||Number(!!group.x1))})}><Download size={14}/>CDXML</a>
              {onUse&&<button className="button secondary small" disabled={busy||!!version.revision.reviewed_at}
                onClick={()=>{setOpen(false);onUse(group)}}>仅载入此图</button>}
            </div>
          </section>)}
        </div>
        {active!==selected&&<div className="ws-buttons">
          {confirm?<><p>将以 {selected.slice(0,8)} 的整稿生成新版本并重新核算。现有版本会保留。</p>
            <button className="button secondary" disabled={busy} onClick={()=>setConfirm(false)}>取消</button>
            <button className="button primary" disabled={busy} onClick={restore}>确认恢复并重新核算</button></>:
            <button className="button secondary" onClick={()=>setConfirm(true)}>恢复此版本</button>}
        </div>}</>:!error&&<Busy>正在读取历史版本…</Busy>}
      </div>
    </Modal>}
  </>
}

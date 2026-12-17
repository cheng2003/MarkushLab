import React,{useEffect,useRef,useState} from 'react'
import {Download, FileInput, History} from 'lucide-react'
import {api} from '../api'
import {Busy, Modal, Mol} from '../common'

const kinds={atom:'原子标签',length:'数量标签',ring:'环系标签',link:'连接基',multiple:'多端片段',substituent:'取代位'}

function Clipboard({onRead,onChange,busy}) {
  const [text,setText]=useState('')
  const [notice,setNotice]=useState('')
  async function pasteObject(){
    setNotice('')
    try{
      const items=await navigator.clipboard.read()
      for(const item of items){
        const type=item.types.find(t=>/(?:x-cdx(?:ml)?|chemdraw(?:\+xml)?|x-mdl-molfile)$/i.test(t))
        if(!type)continue
        const blob=await item.getType(type)
        const ext=type.includes('molfile')?'mol':type.includes('xml')?'cdxml':'cdx'
        setText('');onRead(new File([blob],'structure.'+ext));return
      }
      setNotice('浏览器没有提供结构对象。可直接粘贴结构文本或拖入 CDX 文件。')
    }catch{setNotice('未能读取剪贴板。可粘贴文本或选择结构文件。')}
  }
  function read() {
    const ext=/^\s*<(?:\?xml|CDXML)/i.test(text)?'cdxml':/M  END/.test(text)?'mol':'smi'
    onRead(new File([text],'clipboard.'+ext))
  }
  function paste(e) {
    if(busy||!e.clipboardData)return
    const clip=e.clipboardData
    const file=Array.from(clip.files).find(f=>/\.(cdx|cdxml|mol|smi|smiles)$/i.test(f.name))
    if(file){e.preventDefault();setText('');onRead(file);return}
    for(const type of ['chemical/x-cdxml','application/vnd.chemdraw+xml','chemical/x-mdl-molfile']){
      const raw=clip.getData(type)
      if(!raw)continue
      e.preventDefault()
      setText(raw)
      onRead(new File([raw],type.includes('molfile')?'paste.mol':'paste.cdxml'))
      return
    }
  }
  return <div className="ws-clipboard">
    <textarea onPaste={paste} value={text} onChange={e=>{setText(e.target.value);onChange()}} disabled={busy}
      aria-label="粘贴通式文本" placeholder="粘贴 ChemDraw SMILES、MOL 或 CDXML 文本" rows={4}/>
    {navigator.clipboard?.read&&<button type="button" className="text-button" disabled={busy} onClick={pasteObject}>从剪贴板读取结构对象</button>}
    {notice&&<small role="status">{notice}</small>}
    <small>可以粘贴浏览器提供的结构文本或文件。如果只收到图片或原生对象，请用 CDX、CDXML 或 MOL 文件。</small>
    <button className="button secondary" disabled={busy||!text.trim()} onClick={read}>识别并预览</button>
  </div>
}

export function FormulaIntake({drawing,locked}) {
  const [open,setOpen]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [preview,setPreview]=useState(null)
  const [focus,setFocus]=useState(null)
  const [siteModes,setSiteModes]=useState({})
  const [resolved,setResolved]=useState(null)
  const [problem,setProblem]=useState('')
  const input=useRef()
  const chosen=Object.values(siteModes).filter(s=>s.mode)
  const active=preview?.sites.find(s=>s.index===focus)
  const settings=siteModes[active?.port]||{mode:'',low:0,high:3}
  function changeSite(patch){
    setResolved(null);setProblem('')
    setSiteModes({...siteModes,[active.port]:{...settings,port:active.port,...patch}})
  }
  async function resolve(){
    setBusy(true);setProblem('')
    try{setResolved(await api('/workspace/formula/resolve',{method:'POST',body:{core:preview.core,sites:chosen}}))}
    catch(e){setProblem(e.message)}
    finally{setBusy(false)}
  }
  function reset() {setSiteModes({});setResolved(null);setProblem('');setPreview(null);setError('');setFocus(null)}
  async function read(file) {
    if(!file||busy) return
    reset()
    setBusy(true)
    try {
      if(file.size>1024*1024) throw new Error('结构文件不能超过 1 MB。')
      const body=new FormData()
      body.append('file',file)
      const data=await api('/workspace/formula',{method:'POST',body})
      setPreview(data)
      setFocus(data.sites.find(s=>s.configurable&&['atom','length'].includes(s.kind))?.index??null)
    } catch(e) {setError(e.message)}
    finally {setBusy(false)}
  }
  function accept(match) {
    const formula=resolved||{core:preview.core}
    if(match)drawing.current.openFormula(formula,true)
    else drawing.current.openCanvas(null,formula)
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
            <><div className="ws-site-map"><img src={'data:image/svg+xml;base64,'+preview.diagram} alt="导入的通式预览"/>
                {preview.sites.map(site=><button key={site.port} type="button" aria-label={'定位变量 '+site.label}
                  aria-pressed={focus===site.index} onClick={()=>setFocus(site.index)} style={{left:site.x+'%',top:site.y+'%'}}/>)}</div>
              <div className="ws-buttons">{preview.sites.map(site=><button key={site.port} className="ws-pill"
                aria-pressed={focus===site.index} onClick={()=>setFocus(focus===site.index?null:site.index)}>
                {site.label} · {kinds[site.kind]} · {site.bonds} 个连接端{site.linked&&!site.configurable?' · 变量相连':''}</button>)}</div>
              {active&&<div className="ws-config">
                {!!active.neighbors.length&&<small>直接相连的变量 · {active.neighbors.join('、')}</small>}
                <label>{active.label} 的含义
                  <select aria-label="变量含义" value={settings.mode} onChange={e=>changeSite({mode:e.target.value})}>
                    <option value="">保留原片段标签</option>
                    <option value="rename">修改图中标签</option>
                    {active.configurable&&(active.ring?<option value="aromatic">芳香环内 CH / N</option>:<>
                      <option value="hetero">两个单键之间的 O / S</option>
                      <option value="length">亚甲基重复次数</option>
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
                <p>{resolved.mapped.map(m=>m.original+' → '+m.label+(m.mode==='aromatic'?'（CH / N）':m.mode==='hetero'?'（O / S）':'')).join('，')}</p>
                <Mol compact smiles={resolved.core} xSites={resolved.x_sites} alt="变量定义后的通式"/>
              </div>}
              <small>原图共 {preview.sites.length} 个变量标签 · {preview.stereo} 处潜在立体信息 · {preview.unspecified} 处未指定</small>
              {preview.warnings.map(t=><p key={t} className="v2-warn">{t}</p>)}
              <div className="ws-buttons">
                <button className="button secondary" disabled={locked||!!chosen.length&&!resolved} onClick={()=>accept(false)}>先修改通式</button>
                <button className="button primary" disabled={locked||!!chosen.length&&!resolved} onClick={()=>accept(true)}>确认通式并匹配整批</button>
              </div>
            </>:<p>选择文件或粘贴结构表达式后，在这里检查变量与立体信息。确认前不会启动匹配。</p>}
        </section>
      </div>
    </Modal>}
  </>
}

export function HistoryPicker({workspace,onUse,disabled}) {
  const {root,state:{batch,version}}=workspace
  const [open,setOpen]=useState(false)
  const [versions,setVersions]=useState([])
  const [selected,setSelected]=useState('')
  const [detail,setDetail]=useState(null)
  const [error,setError]=useState('')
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
    api(root+'/revisions/'+selected,{signal}).then(data=>{
      if(signal.aborted)return
      if(data.revision.batch_id!==batch.id||data.revision.id!==selected)throw new Error('历史版本与当前输入不一致。')
      setDetail(data.revision)
    }).catch(e=>{if(!signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[selected,open,root,batch.id])
  if(!active) return null
  return <>
    <button className="button secondary small" disabled={disabled} onClick={()=>{
      setError('');setVersions([]);setSelected('');setDetail(null);setOpen(true)
    }}><History size={15}/>复用历史通式</button>
    {open&&<Modal wide title="本批历史通式" onClose={()=>setOpen(false)}>
      <div className="ws-history">
        {error&&<p role="alert" className="field-error">{error}</p>}
        {!!versions.length&&<select aria-label="选择历史版本" value={selected}
          onChange={e=>{
            if(e.target.value===selected)return
            setError('');setSelected(e.target.value)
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
              {onUse&&<button className="button secondary small" disabled={!!version.revision.reviewed_at}
                onClick={()=>{setOpen(false);onUse(group)}}>仅载入此图</button>}
            </div>
          </section>)}
        </div>
        {active!==selected&&<button className="button secondary" onClick={()=>workspace.open('approval',selected)}>查看整稿</button>}</>:!error&&<Busy>正在读取历史版本…</Busy>}
      </div>
    </Modal>}
  </>
}

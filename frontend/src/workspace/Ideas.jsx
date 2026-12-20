import React,{useState} from 'react'
import {createPortal} from 'react-dom'
import {FolderOpen, BookmarkPlus} from 'lucide-react'
import {Busy,Modal,Mol} from '../common'
import {api} from '../api'

export function SaveIdea({jobId,path,expectedHead}){
  const [open,setOpen]=useState(false)
  const [name,setName]=useState('')
  const [notice,setNotice]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  async function store(){
    setBusy(true);setError('')
    try{
      await api(path+'/workspace/ideas',{method:'POST',body:{job_id:jobId,name,expected_head:expectedHead}})
      setNotice('已存入个人备选');setOpen(false);setName('')
    }catch(e){setError(e.message)}
    finally{setBusy(false)}
  }
  return <div className="id-store">
    {!open?<button type="button" className="text-button" onClick={()=>{setNotice('');setOpen(true)}}>
      <BookmarkPlus size={15}/>存为个人备选</button>:<>
      <input aria-label="方案名称" placeholder="例如 保留完整母核" value={name} maxLength={80}
        onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();if(!busy&&name.trim())store()}}}
        onChange={e=>setName(e.target.value)} disabled={busy}/>
      <button type="button" className="button secondary small" disabled={!name.trim()||busy} onClick={store}>保存方案</button>
      <button type="button" className="text-button" disabled={busy} onClick={()=>setOpen(false)}>取消</button>
      {error&&<span role="alert">{error}</span>}</>}
    {notice&&<small role="status">{notice}</small>}
  </div>
}

export function Ideas({workspace,drawing,locked}){
  const [open,setOpen]=useState(false)
  const [list,setList]=useState(null)
  const [canvases,setCanvases]=useState([])
  const [error,setError]=useState('')
  const [baseline,setBaseline]=useState('')
  const {root,state:{batch}}=workspace
  async function show(){
    setList(null);setError('');setCanvases([]);setOpen(true)
    try{
      const basis=root+'/batches/'+batch.id+'/workspace/'
      const [data,drafts]=await Promise.all([api(basis+'ideas'),api(basis+'canvases')])
      setCanvases(drafts)
      setList(data)
      setBaseline(data[0]?.id)
    }catch(e){setError(e.message)}
  }
  const first=list?.find(o=>o.id===baseline)
  return <>
    <button className="v2-plain id-open" title="恢复暂存画布或比较已保存的个人备选" onClick={show}><FolderOpen size={16}/>个人备选</button>
    {open&&createPortal(<Modal wide title="个人备选" onClose={()=>setOpen(false)}>
      <div className="id-library">
        <p>这里仅显示你在本批次暂存的画布和另存的方案。载入方案会重新匹配，不改动项目稿，也不沿用审核结果或 AI 授权。</p>
        {error?<p role="alert">{error}</p>:!list?<Busy>正在读取个人备选…</Busy>:!list.length?<p>这一批还没有已命名的个人备选。</p>:<>
          <label>比较基准 <select value={baseline} onChange={e=>setBaseline(e.target.value)}>
            {list.map(item=><option value={item.id} key={item.id}>{item.name}</option>)}
          </select></label>
          <div className="id-cards">
            {list.map(item=>{
              const added=item.matched.filter(key=>!first.matched.includes(key))
              const lost=first.matched.filter(key=>!item.matched.includes(key))
              return <section className="v2-panel" key={item.id}>
                <div className="v2-row"><h3>{item.name}</h3><small>{item===first?'基准':item.stale?'旧稿试算':'当前版本'}</small></div>
                <Mol smiles={item.group.core} xSites={item.group.x_sites||0} alt={'个人备选 '+item.name}/>
                <p>自动分配 {item.matched.length} / {batch.records.length} · 锁定 {item.pins.length} 处</p>
                {item.stale&&<p className="v2-warn">基础稿已变化，以下为当时的试算。</p>}
                <details><summary>新增 {added.length} 条，减少 {lost.length} 条</summary>
                  <p>新增 {added.join('、')||'无'}</p><p>减少 {lost.join('、')||'无'}</p>
                  <p>待核对 {item.pending.join('、')||'无'}</p>
                  {item.invalid.length>0&&<p>异常行 {item.invalid.join('、')}</p>}
                </details>
                <button className="button secondary" disabled={locked} onClick={()=>{
                  setOpen(false);drawing.current.openFormula({...item.group,name:item.name},true,item.pins)
                }}>载入并重新匹配</button>
              </section>
            })}
          </div>
        </>}
        {canvases.length>0&&<details className="id-autosaves" open={!list?.length}>
          <summary>自动暂存的画布 · {canvases.length}</summary>
          <p>保留最近五次编辑中可读取的通式和待锁定选区。恢复后需重新试算，当前稿不会改变。</p>
          <div className="id-cards">{canvases.map(item=><section key={item.editor} className="v2-panel">
            <small>{new Date(item.updated*1000).toLocaleString()} · {item.stale?'基于旧稿':'尚未试算'}</small>
            <Mol smiles={item.group.core} xSites={item.group.x_sites} alt="自动暂存的通式"/>
            <button className="button secondary" disabled={locked} onClick={()=>{
              setOpen(false);drawing.current.openCanvas(null,item.group,item.pins)
            }}>恢复到画布</button>
          </section>)}</div>
        </details>}
      </div>
    </Modal>,document.querySelector('.v2'))}
  </>
}

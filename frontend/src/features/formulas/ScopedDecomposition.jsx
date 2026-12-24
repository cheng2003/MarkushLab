import React, { useEffect, useState } from 'react'
import { Pencil } from 'lucide-react'
import { api } from '../../services/api'
import { Badge, Busy, Field, Mol } from '../../components/WorkbenchUi'

function PendingStructure({ item, record }) {
  const [alignment,setAlignment] = useState(0)
  return <div>
    <div className="list-row"><div><strong>{item.id}</strong><small>{item.reason}</small></div></div>
    {(item.core||item.rebuild||item.atoms?.length>1)&&<details className="inline-details">
      <summary>查看失败结构或对齐位置</summary>
      <Mol smiles={record?.key} atoms={item.atoms?.[alignment]} compact monochrome alt={`分子 ${item.id} 的对齐结构`}/>
      {item.core&&<p>尝试的骨架 <code>{item.core}</code></p>}
      {!!item.fragments?.length&&<code>{item.fragments.join(' | ')}</code>}
      {item.rebuild&&<p>还原所得结构 <code>{item.rebuild}</code></p>}
      {item.atoms?.map((_,index)=><button type="button" className="text-button" key={index}
        aria-pressed={alignment===index} onClick={()=>setAlignment(index)}>查看对齐 {index+1}</button>)}
    </details>}
  </div>
}

export default function ScopedDecomposition({ root, batchId, records, openEditor, refresh, onApply }) {
  const [filter,setFilter] = useState('')
  const [selected,setSelected] = useState([])
  const [core,setCore] = useState('')
  const [jobId,setJobId] = useState(null)
  const [starting,setStarting] = useState(false)
  const [preview,setPreview] = useState(null)
  const [error,setError] = useState('')
  const [message,setMessage] = useState('')
  const working = starting || Boolean(jobId)
  const query = filter.trim().toLowerCase()
  const visible = records.filter(record=>!record.problems.length&&record.id.toLowerCase().includes(query)).map(record=>record.id)
  const selectedIds = new Set(selected)
  const canApply = preview?.coverage.exact && !preview.pending.length

  useEffect(() => {
    if (!jobId) return
    let active = true
    let timer
    async function check() {
      try {
        const job = await api(root+'/jobs/'+jobId)
        if (!active) return
        if (job.status === 'queued' || job.status === 'running') {
          timer = setTimeout(check, 600)
          return
        }
        setJobId(null)
        if (job.status === 'done' && job.result?.coverage) setPreview(job.result)
        else setError(job.error || '未取得所选分子的核算结果。')
        refresh().catch(() => {})
      } catch (error) {
        if (active) { setError(error.message); setJobId(null) }
      }
    }
    check()
    return () => { active = false; clearTimeout(timer) }
  }, [jobId,root,refresh])

  function clearPreview() {
    setPreview(null); setError(''); setMessage('')
  }

  function changeCore(value) {
    setCore(value); clearPreview()
  }

  async function previewSelection() {
    clearPreview()
    setStarting(true)
    try {
      const job = await api(root+'/batches/'+batchId+'/decompose', {
        method:'POST', body:{core:core.trim(),input_ids:selected},
      })
      setJobId(job.job_id)
    } catch (error) {
      setError(error.message)
    } finally {
      setStarting(false)
    }
  }

  return <details className="inline-details scoped-decomposition">
    <summary>为选中分子另设通式</summary>
    <div className="stack">
      <Field label="筛选分子编号"><input value={filter} onChange={e=>setFilter(e.target.value)}
        onKeyDown={e=>{if(e.key==='Enter') e.preventDefault()}}/></Field>
      <fieldset className="checks scoped-numbers" disabled={working}>
        <legend>选择分子 · 已选 {selected.length} 条</legend>
        {visible.length>1&&<button type="button" className="text-button" disabled={visible.every(id=>selectedIds.has(id))} onClick={()=>{
          setSelected([...new Set([...selected,...visible])]); clearPreview()
        }}>选中当前列表</button>}
        {visible.map(id=><label key={id}>
          <input type="checkbox" checked={selectedIds.has(id)} onChange={e=>{
            setSelected(e.target.checked ? [...selected,id] : selected.filter(value=>value!==id))
            clearPreview()
          }}/> {id}
        </label>)}
        {!visible.length&&<span className="muted">没有可选编号。</span>}
      </fieldset>
      <Field label="新分组骨架 SMILES"><div className="input-action">
        <input className="mono" maxLength={4000} value={core} disabled={working} onChange={e=>changeCore(e.target.value)}
          onKeyDown={e=>{if(e.key==='Enter') e.preventDefault()}} placeholder="支持 [*:1]、[R1]、R1、* 或 ChemDraw SMILES"/>
        <button type="button" className="button secondary small" disabled={working}
          aria-label="绘制新分组骨架" onClick={()=>openEditor(core,changeCore,{formulaInput:true,title:'绘制新分组骨架'})}><Pencil size={14}/>绘制</button>
      </div></Field>
      <div className="form-strip">
        <button type="button" className="button secondary small" disabled={working||!selected.length||!core.trim()}
          title={!selected.length?'请先勾选分子':!core.trim()?'请先填写或绘制骨架':undefined}
          onClick={previewSelection}>预览所选分子</button>
        {working&&<Busy>本机正在核对拆分与还原…</Busy>}
      </div>
      {preview&&<section className="scoped-preview" aria-label="新分组通式预览">
        <div className="form-strip">
          <Badge tone={canApply?'good':'warn'}>还原通过 {preview.coverage.verified_ids.length} / {selected.length}</Badge>
          <span>漏覆盖 {preview.coverage.missing_ids.length} · 额外覆盖 {preview.coverage.extras.length}</span>
        </div>
        {preview.pending.map(item=><PendingStructure key={item.id} item={item} record={records.find(record=>record.id===item.id)}/>)}
        {preview.groups.map(group=><details className="inline-details" key={group.name}>
          <summary>{group.name} · {Object.keys(group.assignments).length} 条</summary>
          <Mol smiles={group.core} compact monochrome alt="新分组骨架"/>
          <code>{group.core}</code>
          <div className="assignment-list">
            {Object.entries(group.assignments).map(([id,fragments])=><div className="list-row" key={id}>
              <div><strong>{id}</strong><small>{fragments.join(' | ') || '固定结构'}</small></div>
            </div>)}
          </div>
        </details>)}
        <button type="button" className="button secondary small" disabled={!canApply} onClick={()=>{
          try {
            const preserved = onApply(selected,preview.groups)
            clearPreview()
            setMessage(preserved ? '已纳入当前草稿。原通式的自定义组合已保留，请在保存前复核。'
              : '已纳入当前草稿。保存新版本后重算整批覆盖。')
          } catch (error) { setError(error.message) }
        }}>采用新分组</button>
      </section>}
      {error&&<div className="alert error" role="alert">{error}</div>}
      {message&&<div className="alert good" role="status">{message}</div>}
    </div>
  </details>
}

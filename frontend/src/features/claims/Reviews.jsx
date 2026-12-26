import WordLink from '../../components/WordLink'
import React, { useState } from 'react'
import { ClipboardCopy, ExternalLink, FileJson, MessageSquare, SearchCheck, Sparkles } from 'lucide-react'
import { api, fileUrl, dateTime, stageName } from '../../services/api'
import { Badge, Empty, Field, Modal } from '../../components/WorkbenchUi'

const TASKS={scaffold:'骨架与 R 位建议',layering:'案例分层建议',prior_art:'现有技术修订建议'}
const SOURCE={workbuddy:'WorkBuddy',workbuddy_api:'WorkBuddy API',workbuddy_sdk:'WorkBuddy 模型',human:'人工',approved_api:'企业接口',program:'工作台自动分层'}
const STATUS={open:'待处理',accepted:'已采纳',dismissed:'已关闭'}
function PacketForm({project,data,version,selectedRefs,run,refresh,onMaterials}) {
  const root='/projects/'+project
  const [task,setTask]=useState('scaffold')
  const [packet,setPacket]=useState(null)
  const [question,setQuestion]=useState('')
  const [response,setResponse]=useState('')
  const [origin,setOrigin]=useState('workbuddy')
  const [error,setError]=useState('')
  const [pending,setPending]=useState(false)
  const selected=task==='scaffold'?[]:selectedRefs.filter(item=>task==='layering'?['case','support'].includes(item.kind):['prior','support'].includes(item.kind))
  const canPrepare=task==='scaffold'?Boolean(data.batch):Boolean(version&&(task==='layering'||selected.length))
  async function submit(action) {
    setError(''); setPending(true)
    try { await action() }
    catch (error) {setError(error.message)}
    finally {setPending(false)}
  }
  return <section className="panel"><div className="panel-head"><div><h2>准备审核资料</h2></div><Sparkles size={19}/></div>
      <div className="panel-padding stack">
        <Field label="审核任务"><select value={task} onChange={e=>{setTask(e.target.value);setPacket(null);setResponse('');setError('')}}>
          {Object.entries(TASKS).filter(([id])=>id==='scaffold'||data.layering_enabled).map(([id,label])=>
            <option key={id} value={id}>{label}</option>)}</select></Field>
        {task!=='scaffold'&&<div className="form-strip"><span>{version?.revision.title} · 已选证据 {selected.length} 条</span>
          <button className="text-button" onClick={onMaterials}>前往选证据</button></div>}
        <Field label="需要核对的问题"><textarea value={question} onChange={e=>setQuestion(e.target.value)} rows={3} placeholder="可选，例如：检查母项与优选项的范围变化。"/></Field>
        <button className="button primary" disabled={!canPrepare||pending} onClick={()=>submit(async()=>{
          setPacket(await api(root+'/packets',{method:'POST',body:{task,revision_id:task==='scaffold'?null:version.revision.id,
            evidence_ids:selected.map(item=>item.id),question}}));setResponse('')
        })}><FileJson size={17}/>生成审核资料</button>
        {data.workbuddy_api&&<>
          <button className="button secondary" disabled={!canPrepare||pending} onClick={()=>submit(async()=>{
            await api(root+'/packets/auto',{method:'POST',body:{task,revision_id:task==='scaffold'?null:version.revision.id,
              evidence_ids:selected.map(item=>item.id),question}})
            setPacket(null);setResponse('');await refresh()
          })}><Sparkles size={17}/>用 WorkBuddy 自动生成建议</button>
          <p className="muted">本次会发送问题、有效分子编号、证据摘录及相关指导。{task==='scaffold'?'还会发送最多 60 条结构和 24 个骨架候选。':'还会发送条款、取代基和组合示例。分层未选证据时将自动选择参考案例。'}返回结果需人工复核。</p>
        </>}
        {packet&&<>
          <div className="form-strip"><span>复制到企业版 WorkBuddy 后，可将建议粘贴到下方。</span>
            {packet.auto_evidence_ids?.length>0&&<Badge tone="good">自动选取 {packet.auto_evidence_ids.length} 条依据</Badge>}
            <button className="button secondary small" onClick={()=>run(async()=>{
              if (!navigator.clipboard) throw new Error('当前地址未开启浏览器剪贴板权限，请从下方文本框复制。')
              await navigator.clipboard.writeText(packet.prompt)
            },'已复制审核资料。')}><ClipboardCopy size={15}/>复制</button></div>
          <textarea className="code-area" aria-label="WorkBuddy 提示词" rows={7} readOnly value={packet.prompt} onFocus={e=>e.target.select()}/>
          <Field label="意见来源"><select value={origin} onChange={e=>setOrigin(e.target.value)}>{Object.entries(SOURCE).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></Field>
          <Field label="粘贴建议 JSON"><textarea className="code-area" rows={6} value={response} onChange={e=>setResponse(e.target.value)}
            placeholder={'{"suggestions":[{"severity":"warning","text":"…","evidence_ids":[]}]}'} /></Field>
          <button className="button secondary" disabled={!response.trim()||pending} onClick={()=>submit(async()=>{
            let decoded
            try {decoded=JSON.parse(response.trim().replace(/^```(?:json)?\s*|\s*```$/gi,''))}
            catch {throw new Error('建议 JSON 格式有误。请检查括号和引号，再重新导入。')}
            if (!Array.isArray(decoded?.suggestions)) throw new Error('建议 JSON 需要包含 suggestions 数组。')
            await api(root+'/opinions',{method:'POST',body:{packet_id:packet.packet_id,source:origin,suggestions:decoded.suggestions}})
            setResponse('');await refresh()
          })}>导入审核意见</button>
        </>}
        {error&&<div className="alert error" role="alert">{error}</div>}
      </div>
    </section>
}

export default function Reviews({project,data,version,selectedRefs,run,refresh,onMaterials}) {
  const manager=data.project.can_manage===true
  const root='/projects/'+project
  const [resolve,setResolve]=useState(null)
  const [evidence,setEvidence]=useState(null)
  const [guidance,setGuidance]=useState(null)
  const sources=new Map([...selectedRefs,...(version?.references||[])].map(item=>[item.id,item]))
  function evidenceLabel(id,index){
    const item=sources.get(id)
    return item?[item.title,item.label,item.page&&'第 '+item.page+' 页'].filter(Boolean).join(' · '):'查看依据 '+(index+1)
  }
  const versionName=v=>v&&[v.title,dateTime(v.created),'第 '+(data.versions.length-data.versions.indexOf(v))+' 版'].join(' · ')
  return <div className="two-col review-grid">
    <PacketForm {...{project,data,version,selectedRefs,run,refresh,onMaterials}}/>
    <section className="panel"><div className="panel-head"><div><h2>审核意见库</h2></div><SearchCheck size={19}/></div>
      {!data.opinions.length?<Empty title="尚无审核意见" Icon={MessageSquare}/>:<div className="opinion-list">
        {data.opinions.map(row=><article key={row.id} className="opinion">
          <div className="form-strip"><Badge tone={row.body.severity==='major'?'warn':''}>{({info:'提示',warning:'需核查',major:'重要'})[row.body.severity]}</Badge>
            <strong>{row.source==='ollama_lab'?'本地模型实验':row.source==='deepseek'?'DeepSeek-V4.1-Flash-1017':SOURCE[row.source]}</strong>
            <Badge tone={row.status==='accepted'?'good':''}>{row.task==='upper_layering'?'上位取代基草稿':STATUS[row.status]}</Badge></div>
          <p>{row.body.text}</p>
          <div className="chips">{[row.body.claim_id,row.body.compound_id&&'分子 '+row.body.compound_id,row.body.site,row.body.candidate_id]
            .filter(Boolean).map(value=><Badge key={value}>{value}</Badge>)}</div>
          {row.body.alternative_core&&<code>{row.body.alternative_core}</code>}
          <div className="form-strip">{row.body.evidence_ids.map((id,index)=><button key={id} className="text-button"
            onClick={()=>run(async()=>setEvidence(await api(root+'/evidence/'+id)))}>{evidenceLabel(id,index)}</button>)}</div>
          {row.resolution&&<small>{row.resolution} {row.applied_revision&&'· '+(versionName(data.versions.find(v=>v.id===row.applied_revision))||'历史稿')}</small>}
          {row.task==='upper_layering'&&<WordLink className="button secondary small"
            href={'/api'+root+'/layering/upper/'+row.id+'/word?opinion_token='+encodeURIComponent(row.opinion_token)}>导出 Word</WordLink>}
          {(manager||!row.guidance_id)&&row.task!=='upper_layering'&&<div className="form-strip opinion-actions">
            <button className="button secondary small" onClick={()=>setResolve(row)}>记录处理</button>
            {manager&&row.status==='accepted'&&row.task==='layering'&&!row.guidance_id&&
              data.versions.some(item=>item.id===row.applied_revision&&item.reviewed_at)&&
              <button className="button secondary small" onClick={()=>run(async()=>{
                const refs=await Promise.all(row.body.evidence_ids.map(id=>api(root+'/evidence/'+id)))
                const cases=refs.filter(item=>item.kind==='case')
                if (!cases.length) throw new Error('没有可关联的案例证据。')
                setGuidance({row,cases})
              })}>发布通用指导</button>}
            {manager&&row.guidance_id&&<button className="text-button" onClick={()=>setGuidance({row,withdraw:true})}>撤回通用指导</button>}
          </div>}
        </article>)}</div>}
    </section>
    {resolve&&data.opinions.some(row=>row.id===resolve.id&&(manager||!row.guidance_id))&&<Modal title="记录意见处理" onClose={()=>setResolve(null)}><form className="dialog-form" onSubmit={event=>{
      event.preventDefault();const values=Object.fromEntries(new FormData(event.currentTarget))
      run(async()=>{await api(root+'/opinions/'+resolve.id,{method:'PATCH',body:{...values,applied_revision_id:values.applied_revision_id||null}})
        setResolve(null);await refresh()},'处理记录已保存。')
    }}>
      <Field label="处理状态"><select name="status" defaultValue={resolve.status}>{Object.entries(STATUS).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></Field>
      <Field label="处理理由"><textarea name="reason" rows={3} required defaultValue={resolve.resolution}/></Field>
      <Field label="已体现修改的版本"><select name="applied_revision_id" defaultValue={resolve.applied_revision||''}>
        <option value="">选择版本</option>{data.versions.filter(item=>item.id!==resolve.revision_id).map(item=><option key={item.id} value={item.id}>
          {stageName[item.stage]} · {versionName(item)}</option>)}</select></Field>
      <button className="button primary">保存处理记录</button>
    </form></Modal>}
    {guidance&&manager&&<Modal title={guidance.withdraw?'撤回通用指导':'发布通用指导'} onClose={()=>setGuidance(null)}>
      <form className="dialog-form" onSubmit={event=>{
        event.preventDefault(); const body=Object.fromEntries(new FormData(event.currentTarget))
        run(async()=>{
          await api(root+'/opinions/'+guidance.row.id+'/guidance',guidance.withdraw?{method:'DELETE'}:{method:'POST',body})
          setGuidance(null);await refresh()
        },guidance.withdraw?'通用指导已撤回。':'通用指导已发布到部门案例库。')
      }}>
        {guidance.withdraw?<p>撤回后，新的案例检索与证据包将移除此指导。</p>:<>
          <Field label="关联案例证据"><select name="evidence_id">{guidance.cases.map(item=><option key={item.id} value={item.id}>
            {item.title} · {item.label}
          </option>)}</select></Field>
          <Field label="可在部门复用的指导"><textarea name="text" maxLength={900} rows={4} required
            placeholder="填写已获准共享的通用撰写理由。"/></Field>
          <p className="muted">指导会附在已发布的案例证据上，供其他项目检索和参考。</p>
        </>}
        <button className="button primary">{guidance.withdraw?'确认撤回':'确认发布指导'}</button>
      </form>
    </Modal>}
    {evidence&&<Modal title={evidence.label} onClose={()=>setEvidence(null)}><div className="dialog-form">
      <p>{evidence.title} · 第 {evidence.page} 页{evidence.text_source==='ocr'?' · OCR 摘录，需回查原件':evidence.text_source==='llm_ocr'?' · AI 原页精读，可回查原件':''}</p>
      <div className="quote">{evidence.excerpt}</div>
      <a className="button secondary" target="_blank" rel="noreferrer" href={fileUrl(project,evidence.document_id,evidence.page)}>
        <ExternalLink size={16}/>查看原件</a></div></Modal>}
  </div>
}


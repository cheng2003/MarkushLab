import React, {useCallback, useEffect, useRef, useState} from 'react'
import {ArrowRight, Check, ChevronDown, CirclePlus, Download, FileSpreadsheet, FlaskConical,
  Hexagon, LogOut, PanelsTopLeft, RotateCw, ShieldCheck, UploadCloud} from 'lucide-react'
import {api, issueName} from '../api'
import {Busy, Modal, Mol} from '../common'
import {useWorkspace} from './useWorkspace'
import {Bench, Review} from './Workbench'
import './workspace.css'

// User-initiated teaching material only. It follows the normal CSV parser.
// The engine gets neither expected outcomes nor any special-case identifiers.
const sample = ['COc1ccc(F)cc1','CCOc1ccc(F)cc1','CCCOc1ccc(F)cc1','CC(C)Oc1ccc(F)cc1',
  'C1CC1Oc1ccc(F)cc1','NCCOc1ccc(F)cc1','OCCOc1ccc(F)cc1','FC1=CC=C(OCc2ccccc2)C=C1']
const single='[*:1]Oc1ccc(F)cc1'
const examples=[
  {name:'完整流程',rows:sample,core:single,art:7,title:'从一组示例开始',
    detail:'从已有通式提取取代基，反查结构来源，再试试分层和 Word 导出。'},
  {name:'环内变化',rows:['COc1cc(F)ccc1','CCOc1cc(F)ccc1','CCCOc1cc(F)ccc1','CC(C)Oc1cc(F)ccc1',
    'C1CC1Oc1cc(F)ccc1','COc1nc(F)ccc1','CCOc1nc(F)ccc1','CCCOc1nc(F)ccc1'],
    core:'[*:1]Oc1cc(F)ccc1',art:7,title:'把环上的 CH 和 N 设为 X',
    detail:'载入示例通式，先看未匹配的编号。试用补入 X 的建议，再对齐代表分子核对位置。'},
  {name:'双变量',rows:['COc1ccc(NC)cc1','CCOc1ccc(NCC)cc1','CCCOc1ccc(NCCC)cc1','COc1ccc(NCC)cc1',
    'CCOc1ccc(NC)cc1','COc1ccc(NCc2ccccc2)cc1','CCOc1ccc(NC2CC2)cc1','CCCOc1ccc(NCCO)cc1'],
    core:'[*:1]Oc1ccc(N[*:2])cc1',art:5,title:'比较取代基组合',
    detail:'只查看或导出 R²，预览限制组合前后的正文和范围。取消后原稿保持不变。'},
  {name:'变长链',rows:Array.from({length:146},(_,i)=>'C'.repeat(1+Math.floor(i/13))+'C(=O)N'+'C'.repeat(1+i%13)+'Oc1ccc(F)cc1'),
    core:single,art:42,title:'试算 146 条不同结构',
    detail:'从代表分子开始，请 AI 比较不同连接段和侧链切法，再将建议带入整批核对。'},
]
function sampleFile(example){
  const csv=['ID,SMILES',...example.rows.map((value,i)=>String(i+1).padStart(3,'0')+','+value)].join('\n')
  return new File([csv],'合成示例-'+example.name+'-'+example.rows.length+'条.csv',{type:'text/csv'})
}

const steps = [['import','导入化合物'],['design','通式设计'],['check','取代基核对'],
               ['scope','分层与范围'],['document','正文与导出']]

function StepNav({step,batch,navigate,version}) {
  const verified=version?.job.result?.validation?.status==='verified'
  const done={import:!!batch,design:!!version,check:verified,scope:false,document:false}
  return <nav className="v2-steps" aria-label="工作步骤">
    {steps.map(([id,title],i)=><button key={id} disabled={!batch&&i>0} onClick={()=>navigate({step:id})}
      aria-current={step===id?'step':undefined} className={step===id?'here':done[id]?'done':''}>
      <span>{step!==id&&done[id]?<Check size={15}/>:i+1}</span>{title}
    </button>)}
  </nav>
}

function ImportPanel({onImport,busy,project}) {
  const file = useRef()
  const [exampleIndex,setExampleIndex]=useState(0)
  const example=examples[exampleIndex]
  const [over,setOver] = useState(false)
  return <section className="v2-intro">
    <div className="v2-copy">
      <span className="v2-tag"><FileSpreadsheet size={16}/> 输入清单</span>
      <h1>导入化合物</h1>
      <p>先检查编号与结构，再决定从哪里开始设计通式。</p>
      <div className={'v2-drop'+(over?' over':'')} onDragOver={e=>{e.preventDefault();setOver(true)}}
        onDragLeave={()=>setOver(false)} onDrop={e=>{
          e.preventDefault(); setOver(false)
          if(!busy && e.dataTransfer.files.length) onImport(e.dataTransfer.files[0])
        }}>
        <UploadCloud size={33} strokeWidth={1.6}/>
        <strong>拖入 Excel 或 CSV 文件</strong>
        <span>包含编号和 SMILES 两列，文件不超过 5 MB</span>
        <input ref={file} type="file" aria-label="导入清单" hidden accept=".csv,.xlsx" onChange={e=>{
          const picked=e.target.files[0]; e.target.value=''; if(picked) onImport(picked)
        }}/>
        <button className="button primary" disabled={busy} onClick={()=>file.current.click()}>
          {busy?'正在校验…':'选择文件'}<ArrowRight size={16}/></button>
        <a href="/api/templates/molecules.xlsx"><Download size={15}/>下载导入模板</a>
      </div>
      <small>{project?'导入后保存在当前项目。':'导入后自动新建项目。'}请只使用可用于开发的模拟数据。</small>
    </div>
    <div className="v2-example">
      <div className="v2-example-label"><span>试用案例 · 合成数据</span><span>{example.rows.length} 条</span></div>
      <div className="v2-scenarios">
        {examples.map((item,index)=><button key={item.name} aria-pressed={exampleIndex===index}
          onClick={()=>setExampleIndex(index)}>{item.name}</button>)}
      </div>
      <div className="v2-example-art"><Mol smiles={example.rows[example.art]} alt="合成示例结构"/></div>
      <div><h2>{example.title}</h2>
        <p>{example.detail}</p>
        <button className="button secondary" onClick={()=>onImport(sampleFile(example),example.name)} disabled={busy}>
          <FlaskConical size={17}/>载入 {example.rows.length} 条合成示例</button>
      </div>
    </div>
  </section>
}

function Inputs({batch,navigate}) {
  return <section className="v2-panel v2-inputs">
    <div className="v2-row"><div><h2>输入清单</h2><p>{batch.filename} · {batch.records.length} 条输入，{batch.valid} 条有效，{batch.unique} 种不同的有效结构</p></div>
      <button className="button primary" onClick={()=>navigate({step:'design'})}>进入通式设计<ArrowRight size={16}/></button></div>
    <div className="v2-scroll"><table><thead><tr><th>原始行</th><th>编号</th><th>原始结构</th><th>输入检查</th><th>操作</th></tr></thead>
      <tbody>{batch.records.map(row=><tr key={row.line}><td>{row.line}</td><td>{row.id||'缺少编号'}</td>
        <td><Mol compact smiles={row.key} alt={'输入 '+row.id}/></td>
        <td>{row.problems.concat(row.warnings||[]).map(key=>issueName[key]||key).join('，')||'有效'}</td>
        <td><button className="text-button" disabled={!!row.problems.length}
          onClick={()=>navigate({line:row.line,mode:'representative',step:'design'})}>选作代表分子</button></td></tr>)}</tbody>
    </table></div><small>保留每一条输入及其原始编号。导入另一批化合物时请新建项目。</small>
  </section>
}

function Project({id,onLogout,onImport,importing,tools,choose,actor}) {
  const workspace={...useWorkspace(id,onLogout),actor}
  const {state,cursor,problem,busy,refresh,navigate}=workspace
  if (!state&&!problem) return <Busy>正在读取项目…</Busy>
  const step=cursor?.step||'import'
  const batch=state?.batch
  const stage=state?.version?.revision.stage
  if(stage&&stage!==1) {
    const title=stage===2?'分层撰写':'现有技术对照与修订'
    return <section className="v2-panel v2-inputs">
      <h2>{state.project.name}</h2>
      <p>当前稿已进入“{title}”。新版工作台目前支持基础通式，请到经典工作台继续处理这份稿件。</p>
      <a className="button primary" href="/?classic=1" onClick={()=>choose(id,stage===2?'layering':'prior')}>
        在经典工作台继续{title}<ArrowRight size={16}/>
      </a>
    </section>
  }
  return <>
    <StepNav {...{step,batch,navigate}} version={state?.version}/>
    {problem&&<div role="alert" className="alert error">{problem} <button className="text-button" onClick={()=>refresh()}>重新读取</button></div>}
    {state&&!batch&&<ImportPanel project={id} onImport={onImport} busy={importing}/>}
    {batch&&<div className="v2-frame">
      <div className="v2-row v2-project-title">
        <div><h1>{state.project.name}</h1>
          <span className="v2-meta">{batch.records.length} 条输入 · {batch.unique} 种有效结构</span>
          {batch.valid<batch.records.length&&<button className="text-button v2-warn" onClick={()=>navigate({step:'import'})}>{batch.records.length-batch.valid} 条输入异常</button>}</div>
        <div><span className="v2-meta">{state.version?'当前稿 '+state.version.revision.id.slice(0,8):'尚未采用方案'}</span>
          <button className="v2-icon" aria-label="重新读取项目" disabled={busy} onClick={()=>refresh()}><RotateCw size={16}/></button></div>
      </div>
      {step==='import'?<Inputs {...{batch,navigate}}/>:
        step==='design'||step==='check'?<Bench {...{workspace,tools}}/>:<Review workspace={workspace}/>}
    </div>}
  </>
}

export default function DesignWorkspace({user,onLogout,...tools}) {
  const [projects,setProjects]=useState(null)
  const [project,setProject]=useState('')
  const [reload,setReload]=useState(0)
  const exampleKey='markushlab.examples.'+user.id
  const [exampleBatches,setExampleBatches]=useState(()=>{
    try {
      const stored=JSON.parse(sessionStorage.getItem(exampleKey))||[]
      return new Map(stored.map(pair=>Array.isArray(pair)?pair:[pair,'完整流程']))
    } catch {return new Map()}
  })
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [adding,setAdding]=useState(false)
  const storageKey='markushlab.project.'+user.id
  const choose=useCallback((id,tab='structure')=>{
    setProject(id)
    setError('')
    try {sessionStorage.setItem(storageKey,JSON.stringify({project:id,tab,versionId:null}))} catch {}
  },[storageKey])
  const load=useCallback(async()=>{
    try {
      const items=await api('/projects')
      setProjects(items)
      let stored
      try {stored=JSON.parse(sessionStorage.getItem(storageKey))?.project} catch {}
      choose(items.find(p=>p.id===stored)?.id||items[0]?.id||'')
    } catch(e) {if (e.status===401) onLogout(); else setError(e.message)}
  },[storageKey,choose,onLogout])
  useEffect(()=>{load()},[load])

  async function create(name) {
    const {id}=await api('/projects',{method:'POST',body:{name}})
    setProjects(list=>[{id,name},...list])
    choose(id)
    return id
  }
  async function act(task) {
    if(busy) return
    setBusy(true)
    setError('')
    try {await task()} catch(e) {if(e.status===401) onLogout(); else setError(e.message)}
    finally {setBusy(false)}
  }
  function onImport(file,example=false) {
    act(async()=>{
      if(!/\.(csv|xlsx)$/i.test(file.name)||file.size>5*1024*1024) throw new Error('请选择不超过 5 MB 的 .csv 或 .xlsx 文件。')
      const id=project||await create(file.name.replace(/\.[^.]+$/,'').slice(0,120).trim()||'新项目')
      const body=new FormData()
      body.append('file',file)
      const result=await api('/projects/'+id+'/imports?start=validate_only',{method:'POST',body})
      if(!result.batch_id||result.job_id!==null) throw new Error('未收到仅导入回执，请刷新项目后核对。')
      // Only a deliberate sample import offers the optional worked example.
      if(example) {
        const ids=[...exampleBatches,[result.batch_id,example]]
        setExampleBatches(new Map(ids))
        try {sessionStorage.setItem(exampleKey,JSON.stringify(ids))} catch {}
      }
      setReload(i=>i+1)
    })
  }
  return <div className="v2">
    <header className="v2-top">
      <div className="v2-brand"><Hexagon size={28} strokeWidth={2.6}/> MarkushLab <span>V2</span></div>
      {projects?.length>0&&<label className="v2-select">
        <select aria-label="切换项目" disabled={busy} value={project} onChange={e=>choose(e.target.value)}>
          {projects.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select><ChevronDown size={15}/>
      </label>}
      <button className="v2-plain" disabled={!projects||busy} onClick={()=>setAdding(true)}><CirclePlus size={16}/>新建项目</button>
      <span className="v2-spacer"/>
      <span className="v2-policy"><ShieldCheck size={15}/>{user.local_only?'仅本机计算 · 外部 AI 已关闭':'外部 AI 可用 · 仅用获授权的数据'}</span>
      <a className="v2-plain" href="/?classic=1"><PanelsTopLeft size={16}/>经典工作台</a>
      {!user.local_preview&&<button className="v2-icon" aria-label="退出登录"
        onClick={()=>act(async()=>{await api('/logout',{method:'POST'});onLogout()})}><LogOut size={16}/></button>}
    </header>
    <main className="v2-main">
      {error&&!adding&&<div className="alert error" role="alert">{error} <button className="text-button" onClick={()=>{setReload(i=>i+1);load()}}>刷新项目</button></div>}
      {project?<Project key={project+':'+reload} id={project} actor={user.id} importing={busy} {...{onImport,onLogout,choose}}
        tools={{...tools,exampleBatches,exampleFormula:id=>({name:'教学示例',
          core:examples.find(item=>item.name===exampleBatches.get(id))?.core||single})}}/>:
        projects?<><StepNav step="import"/><ImportPanel {...{onImport,busy}}/></>:!error&&<Busy>正在加载项目…</Busy>}
    </main>
    {adding&&<Modal title="新建项目" onClose={()=>setAdding(false)} pending={busy}>
      <form className="dialog-form" onSubmit={e=>{
        e.preventDefault()
        const name=new FormData(e.currentTarget).get('name').trim()
        if(name) act(async()=>{await create(name);setAdding(false)})
      }}>
        <label>项目名称 <input name="name" autoFocus required pattern=".*\S.*" maxLength={120} placeholder="输入项目名称"/></label>
        {error&&<p className="alert error">{error}</p>}
        <button className="button primary" disabled={busy}>创建项目</button>
      </form>
    </Modal>}
  </div>
}

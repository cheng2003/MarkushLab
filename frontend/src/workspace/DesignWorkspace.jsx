import React, {useCallback, useEffect, useRef, useState} from 'react'
import {ArrowRight, Check, CirclePlus, Download, FileSpreadsheet, FlaskConical,
  Hexagon, LogOut, MessageSquare, RotateCw, ShieldCheck, UploadCloud} from 'lucide-react'
import {api, issueName} from '../api'
import {Busy, Modal, Mol} from '../common'
import RevisionActions from './RevisionActions'
import {useWorkspace} from './useWorkspace'
import {Bench, Review} from './Workbench'
import {ProjectMenu,ProjectPicker} from './ProjectMenu'
import {titles} from './ProjectToolNames'
import FeedbackDialog from '../feedback'
import './workspace.css'
import './project.css'

const ProjectTools=React.lazy(()=>import('./ProjectTools'))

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
  {name:'混合异常',rows:[...['C','CC','CCC','CCCC','CCCCC','CCCCCC'].map(side=>side+'Oc1cc(F)ccc1'),
    'Fc1cccc(OCCC(C)(C)COc2cccc(F)c2)c1','COc1nc(F)ccc1'],
    core:'[*:1]Oc1cc(F)ccc1',art:6,title:'先补原子变量，再核对两种切法',
    detail:'载入示例通式并预览。先处理环上差异，再回矩阵比较剩余编号的两种归属。'},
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
  const validation=version?.job.result?.validation
  const reviewed=!!version?.revision.reviewed_at
  const result=version?.job.result
  const passed=validation?.status==='verified'&&result?.verified_ids?.length===batch?.records.length&&
    !validation.issues?.length&&!result.alignment?.review_ids?.length&&!result.alignment?.unassessed_ids?.length&&
    !result.drawing_summary?.rows?.some(r=>r.review||r.status==='unmatched')&&
    !batch?.records.some(r=>r.warnings?.length||r.problems.length)
  const done={import:!!batch,design:!!version,check:passed||version?.revision.stage>1,
    scope:!!reviewed&&version?.revision.stage>=2&&!!result?.exact}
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

const tasks={rules:'design',assignments:'check',approval:'check',layers:'scope',prior:'scope',draft:'document'}
const defaults={2:'layers',3:'prior'}
function Project({id,user,onLogout,onImport,importing,tools,onDelete,feedback}){
  const workspace=useWorkspace(id,onLogout)
  const {state,cursor,problem,busy,refresh,navigate}=workspace
  const [refs,setRefs]=useState([])
  const [panel,setPanel]=useState(null)
  const [copy,setCopy]=useState(null)
  const [copying,setCopying]=useState(false)
  const [copyError,setCopyError]=useState('')
  const batch=state?.batch
  const revision=state?.version?.revision
  const stage=revision?.stage
  const manager=!!user.admin||state?.project.role==='reviewer'
  const layering=state?.layering_enabled===true
  const step=cursor?.step||'import'
  const storageKey='markushlab.panel.'+user.id+'.'+id
  const [remembered]=useState(()=>{
    try{return JSON.parse(sessionStorage.getItem(storageKey))}catch{return null}
  })
  const preferred=panel??remembered
  const choice=preferred?.batch===batch?.id&&preferred?.head===revision?.id&&
    Object.hasOwn(titles,preferred?.tool)?preferred:null
  // A later draft has its own data contract. Never address it as a basic draft.
  const later=stage>1
  const fallback=later?{design:'rules',check:'approval',scope:defaults[stage],document:'draft'}[step]:null
  const tool=choice?.tool||fallback
  const selected=choice?.selected||null
  function open(name='',target=null){
    const next={tool:name,selected:target,head:revision?.id,batch:batch?.id}
    setPanel(next)
    try{
      if(name)sessionStorage.setItem(storageKey,JSON.stringify(next))
      else sessionStorage.removeItem(storageKey)
    }catch{}
    if(tasks[name]&&tasks[name]!==step&&batch)navigate({step:tasks[name]})
  }
  function changeStep(change){
    open()
    navigate(change)
  }
  function close(){
    if(later)changeStep({step:tasks[defaults[stage]]})
    else open()
  }
  function askCopy(){
    setCopyError('');setCopy(revision.id)
  }
  async function fork(){
    if(copying)return
    setCopying(true)
    try{
      await api(workspace.root+'/revisions/'+copy+'/editable-copy',{method:'POST'})
      setCopy(null);open()
      await refresh('design')
    }catch(e){e.status===401?onLogout():setCopyError(e.message)}
    finally{setCopying(false)}
  }
  const projectWorkspace={...workspace,actor:user.id,modelEnabled:!user.local_only,onLogout,open,navigate:changeStep}
  if(!state&&!problem)return <Busy>正在读取项目…</Busy>
  const prohibited=(later&&tool!=='history'&&tool!=='materials'&&step!=='import'||['layers','prior','opinions'].includes(tool))&&!layering
  return <>
    <StepNav step={step} batch={batch} navigate={changeStep} version={state?.version}/>
    {problem&&<div role="alert" className="alert error">{problem} <button className="text-button" onClick={()=>refresh()}>重新读取</button></div>}
    {state&&<div className="v2-frame">
      <div className="v2-row v2-project-title">
        <div><h1 title={state.project.name}>{state.project.name}</h1>
          {batch&&<span className="v2-meta">{batch.records.length} 条输入 · {batch.unique} 种有效结构</span>}
          {batch?.valid<batch?.records.length&&<button className="text-button v2-warn" onClick={()=>changeStep({step:'import'})}>{batch.records.length-batch.valid} 条输入异常</button>}</div>
        <div className="pj-actions">
          {batch&&<span className="v2-meta">{revision?(revision.reviewed_at?'已审核 ':'当前稿 ')+revision.id.slice(0,8):'尚未采用方案'}</span>}
          {!selected&&stage===1&&!revision.reviewed_at&&<RevisionActions workspace={projectWorkspace} close={()=>open()}/>}
        {!selected&&stage===1&&revision.reviewed_at&&<button className="button secondary small" onClick={askCopy}>建立修订稿</button>}
          {!tool&&step==='design'&&batch&&<button className="button secondary small" title="比较通式方案、逐层合并、调整组合规则或使用 AI 深化" onClick={()=>open('rules')}>高级通式设置</button>}
          {!tool&&step==='check'&&revision&&<button className="button secondary small" onClick={()=>open('assignments')}>切分与归属</button>}
          {!tool&&['check','scope','document'].includes(step)&&revision&&<button className="button secondary small" onClick={()=>open('approval')}>核对与审核</button>}
          {!tool&&step==='scope'&&revision&&layering&&<button className="button secondary small" onClick={()=>open('layers')}>案例与分层撰写</button>}

          <ProjectMenu project={state.project} allowPrior={!!revision?.reviewed_at&&stage<3&&tool!=='prior'&&layering} {...{user,open,onDelete,onLogout,layering,manager,feedback}}/>
          <button className="v2-icon" aria-label="重新读取项目" disabled={busy} onClick={()=>refresh()}><RotateCw size={16}/></button>
        </div>
      </div>
      {prohibited?<div className="alert warn">此稿已进入后续撰写阶段，当前账号未开放该功能。可从项目管理查看基础历史稿。</div>:
        tool?<React.Suspense fallback={<Busy>正在打开项目工具…</Busy>}>
          <ProjectTools key={[tool,selected,revision?.id].join('/')} workspace={projectWorkspace}
            primary={later&&tool===fallback&&!selected} {...{tool,selected,tools,manager,open,close,refs,setRefs}}/>
        </React.Suspense>:
        !batch?<ImportPanel project={id} onImport={onImport} busy={importing}/>:
        step==='import'?<Inputs batch={batch} navigate={changeStep}/>:
        step==='design'||step==='check'?<Bench workspace={projectWorkspace} tools={tools}/>:<Review workspace={projectWorkspace}/>}
      {copy&&<Modal title="从已审核稿建立修订稿" onClose={()=>{if(!copying)setCopy(null)}} pending={copying}>
        <div className="dialog-form">
          <p>将复制版本 {copy.slice(0,8)} 的通式、取值和规则，保留已锁定的归属并重新核算。原稿和审核记录将保留，修订稿需要重新审核。</p>
          {copyError&&<p role="alert" className="alert error">{copyError}</p>}
          <div className="modal-footer">
            <button className="button secondary" disabled={copying} onClick={()=>setCopy(null)}>取消</button>
            <button className="button primary" disabled={copying||copy!==revision?.id} onClick={fork}>确认建立修订稿</button>
          </div>
        </div>
      </Modal>}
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
  const [notice,setNotice]=useState('')
  const [adding,setAdding]=useState(false)
  const [feedback,setFeedback]=useState(false)
  const storageKey='markushlab.project.'+user.id
  const choose=useCallback(id=>{
    setProject(id)
    setNotice('')
    setError('')
    try {sessionStorage.setItem(storageKey,JSON.stringify({project:id}))} catch {}
  },[storageKey])
  const load=useCallback(async()=>{
    try {
      const items=await api('/projects')
      setProjects(items)
      let stored
      try {
        const saved=sessionStorage.getItem(storageKey)
        stored=saved?.startsWith('{')?JSON.parse(saved).project:saved
      }catch{}
      choose(items.find(p=>p.id===stored)?.id||items[0]?.id||'')
    } catch(e) {if (e.status===401) onLogout(); else setError(e.message)}
  },[storageKey,choose,onLogout])
  useEffect(()=>{load()},[load])

  function onDelete(id) {
    const remaining=projects.filter(p=>p.id!==id)
    setProjects(remaining)
    choose(remaining[0]?.id||'')
    setNotice('项目已删除。')
  }
  async function create(name,description='') {
    const {id}=await api('/projects',{method:'POST',body:{name,description}})
    setProjects(list=>[{id,name,description,role:'reviewer',owner:user.username},...list])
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
      <div className="v2-brand"><Hexagon size={28} strokeWidth={2.6}/> MarkushLab</div>
      {projects?.length>0&&<ProjectPicker {...{projects,project,choose}} disabled={busy}/>}
      <button className="v2-plain" disabled={!projects||busy} onClick={()=>setAdding(true)}><CirclePlus size={16}/>新建项目</button>
      <span className="v2-spacer"/>
      <span className="v2-policy"><ShieldCheck size={15}/>{user.local_only?'仅本机计算 · 外部 AI 已关闭':'外部 AI 可用 · 仅用获授权的数据'}</span>
      {!project&&<button className="v2-icon" aria-label="意见反馈" onClick={()=>setFeedback(true)}><MessageSquare size={16}/></button>}
      {!user.local_preview&&<button className="v2-icon" aria-label="退出登录"
        onClick={()=>act(async()=>{await api('/logout',{method:'POST'});onLogout()})}><LogOut size={16}/></button>}
    </header>
    <main className="v2-main">
      {notice&&<div className="alert good" role="status"><span>{notice}</span><button className="text-button" onClick={()=>setNotice('')}>关闭</button></div>}
      {error&&!adding&&<div className="alert error" role="alert">{error} <button className="text-button" onClick={()=>{setReload(i=>i+1);load()}}>刷新项目</button></div>}
      {project?<Project key={project+':'+reload} id={project} importing={busy} feedback={()=>setFeedback(true)} {...{user,onImport,onLogout,onDelete}}
        tools={{...tools,exampleBatches,exampleFormula:id=>({name:'教学示例',
          core:examples.find(item=>item.name===exampleBatches.get(id))?.core||single})}}/>:
        projects?<><StepNav step="import"/><ImportPanel {...{onImport,busy}}/></>:!error&&<Busy>正在加载项目…</Busy>}
    </main>
    {feedback&&<FeedbackDialog page="撰写工作台" admin={user.admin} onClose={()=>setFeedback(false)}/>}
    {adding&&<Modal title="新建项目" onClose={()=>{setAdding(false);setError('')}} pending={busy}>
      <form className="dialog-form" onSubmit={e=>{
        e.preventDefault()
        const values=new FormData(e.currentTarget)
        const name=values.get('name').trim()
        if(!name){setError('请输入项目名称。');return}
        act(async()=>{await create(name,values.get('description').trim());setAdding(false)})
      }}>
        <label>项目名称 <input name="name" autoFocus required maxLength={120} placeholder="输入项目名称"/></label>
        <label>项目说明<textarea name="description" maxLength={600} rows={3} placeholder="可选"/></label>
        {error&&<p role="alert" className="alert error">{error}</p>}
        <button className="button primary" disabled={busy}>创建项目</button>
      </form>
    </Modal>}
  </div>
}

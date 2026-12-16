import React, { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ArrowRight, BookOpen, ChevronDown, ChevronRight, CircleCheck, Eye, EyeOff, FlaskConical, Folder, Hexagon, History, LayoutGrid, LogOut, MessageSquare, Plus, ShieldCheck, Trash2, Upload, UserRound, Users, X } from 'lucide-react'
import { api, dateTime, shortId, stageName } from './api'
import { ActionStatus, Badge, Busy, Empty, Field, Modal } from './common'
import StructureWorkspace from './structures'
import Materials from './materials'
import Reviews from './reviews'
import Layering from './layering'
import PriorArt from './priorArt'
import FeedbackDialog from './feedback'
import './styles.css'
import './Stage1Status.css'

const StructureEditor = lazy(() => import('./Editor'))

class EditorErrorBoundary extends React.Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }
  static getDerivedStateFromError(error) {
    return { error }
  }
  render() {
    if (!this.state.error) return this.props.children
    return <Modal title="编辑器载入失败" onClose={this.props.onClose}>
      <div className="dialog-form">
        <p className="alert error" role="alert">前端资源已更新或编辑器载入异常，请刷新页面后重试。</p>
        <div className="modal-footer">
          <button type="button" className="button secondary" onClick={this.props.onClose}>关闭</button>
          <button type="button" className="button primary" onClick={() => window.location.reload()}>刷新页面</button>
        </div>
      </div>
    </Modal>
  }
}
const NAV = [
  { id: 'structure', label: '基础通式', icon: FlaskConical, stage: 1 },
  { id: 'layering', label: '分层撰写', icon: BookOpen, stage: 2 },
  { id: 'history', label: '版本记录', icon: History },
]
const workspaceLabel = {prior:'现有技术对照与修订',materials:'专利材料',review:'审核意见'}
const stageWorkspace = {1:'structure',2:'layering',3:'prior'}
const workspaceTabs = new Set([...NAV.map(item => item.id), ...Object.keys(workspaceLabel)])

function Brand() {
  return <div className="brand"><div className="brand-icon"><Hexagon size={25}/><span/></div>
    <div><strong>MarkushLab</strong><span>小分子专利工作台</span></div></div>
}

function PasswordField({ label, name, autoComplete, placeholder, minLength, maxLength }) {
  const [visible, setVisible] = useState(false)
  return <Field label={label}>
    <div className="password-input">
      <input name={name} type={visible ? 'text' : 'password'} autoComplete={autoComplete} required
        minLength={minLength} maxLength={maxLength} placeholder={placeholder}/>
      <button type="button" className="icon-button password-toggle" aria-label={visible ? '隐藏密码' : '显示密码'}
        onClick={() => setVisible(!visible)}>{visible ? <EyeOff size={17}/> : <Eye size={17}/>}</button>
    </div>
  </Field>
}

function Login({ onLogin }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [config, setConfig] = useState(null)
  const [mode, setMode] = useState('login')
  useEffect(() => { api('/config').then(setConfig).catch(() => setConfig({ mailbox: false })) }, [])
  const mailbox = Boolean(config?.mailbox)
  const domain = config?.domains?.[0] || 'simcere.com'
  async function submit(event) {
    event.preventDefault()
    const values = Object.fromEntries(new FormData(event.currentTarget))
    setBusy(true)
    setError('')
    try {
      if (mailbox) {
        onLogin(await api('/mailbox-login', { method: 'POST', body: { email: values.email } }))
        return
      }
      if (mode === 'register') {
        if (values.password !== values.confirm) throw new Error('两次输入的密码不一致。')
        onLogin(await api('/register', { method: 'POST', body: { username: values.username, password: values.password } }))
      } else {
        onLogin(await api('/login', { method: 'POST', body: values }))
      }
    }
    catch (error) { setError(error.message) }
    finally { setBusy(false) }
  }
  function switchMode(next) {
    setMode(next)
    setError('')
  }
  return <div className="login-page"><div className="login-art">
    <Brand/><svg viewBox="0 0 380 290" aria-hidden="true"><g fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M55 152 106 123 156 152 156 211 106 240 55 211Z M156 152 206 123 256 152 256 211 206 240 156 211 M206 123 206 65 256 36 306 65 306 123 256 152 M306 65 350 40 M55 152 18 130 M106 240 106 273"/>
      <path d="M68 157 106 136 M68 206 106 227 M218 71 256 49 M294 71 294 116 M219 229 245 213"/>
      </g><g fill="currentColor"><circle cx="18" cy="130" r="4"/><circle cx="350" cy="40" r="4"/><circle cx="106" cy="273" r="4"/></g>
    </svg><h1>小分子专利<br/>撰写与审核</h1>
  </div><form className="login-form" onSubmit={submit}><div className="login-symbol"><ShieldCheck size={25}/></div>
    <h2>{mailbox ? '登录工作台' : mode === 'register' ? '注册账号' : '登录工作台'}</h2>
    {config === null ? <p>正在连接…</p> : mailbox
      ? <p>输入公司邮箱即可进入，无需密码。</p>
      : mode === 'register'
        ? <p>注册新账号，密码由你自己设置。</p>
        : <p>使用账号密码登录，或注册新账号。</p>}
    {config === null ? null : mailbox
      ? <Field label="公司邮箱"><input name="email" type="email" autoComplete="email" required autoFocus placeholder={`name@${domain}`}/></Field>
      : mode === 'register'
        ? <>
            <Field label="公司邮箱"><input name="username" type="email" autoComplete="username" required autoFocus minLength={2} maxLength={64} pattern="[a-z0-9._@-]+@simcere\.com" placeholder="name@simcere.com"/></Field>
            <PasswordField label="密码" name="password" autoComplete="new-password" minLength={6} maxLength={300} placeholder="至少 6 位"/>
            <PasswordField label="确认密码" name="confirm" autoComplete="new-password" minLength={6} maxLength={300} placeholder="再次输入密码"/>
          </>
        : <>
            <Field label="账号"><input name="username" autoComplete="username" required autoFocus placeholder="输入账号"/></Field>
            <PasswordField label="密码" name="password" autoComplete="current-password" placeholder="输入密码"/>
          </>}
    {error && <div className="alert error" role="alert">{error}</div>}
    <button className="button primary" disabled={busy || config === null}>{busy ? (mode === 'register' ? '正在注册…' : '正在登录…') : (mode === 'register' ? '注册并登录' : '登录')}<ArrowRight size={17}/></button>
    {mailbox
      ? <p className="muted">试用模式：邮箱仅用于记录归属，未做校验。</p>
      : <p className="muted">{mode === 'register' ? '已有账号？' : '没有账号？'}<button type="button" className="text-button" onClick={() => switchMode(mode === 'register' ? 'login' : 'register')}>{mode === 'register' ? '直接登录' : '注册新账号'}</button></p>}
  </form></div>
}

function HistoryPanel({ versions, opinions = [], headId, onVersion, layeringEnabled, onReview }) {
  const upperRevIds = new Set(
    layeringEnabled
      ? opinions.filter(row => row.task === 'upper_layering').map(row => row.revision_id)
      : []
  )
  return <section className="panel">
    <div className="panel-head">
      <div><h2>草稿版本</h2><p>点击任意历史版本，可直接切换查看该版的基础稿及对应的分层稿。</p></div>
      {layeringEnabled && versions.length>0
        ? <button type="button" className="button secondary small" onClick={onReview}>审核意见</button>
        : <History size={18}/>}
    </div>
    {!versions.length && <Empty title="尚无草稿版本"/>}
    {versions.map(v => <button key={v.id} type="button" className="list-link" disabled={v.stage>1&&!layeringEnabled}
      onClick={() => onVersion(v.id)}>
      <div><strong>{v.title}</strong><small>{stageName[v.stage]} · {shortId(v.id)} · {dateTime(v.created)}</small></div>
      <div className="chips">
        {v.id === headId && <Badge tone="good">当前</Badge>}
        {v.reviewed_at && v.stage===1 && v.validation_status!=='verified'
          ? <Badge tone="warn">{v.validation_status?'已审核 · 差异待核对':'已审核 · 需重新核对'}</Badge>
          : <Badge tone={v.reviewed_at ? 'good' : ''}>{v.reviewed_at ? '已确认' : '待审核'}</Badge>}
        {upperRevIds.has(v.id) && <Badge tone="good">含分层稿</Badge>}
      </div>
    </button>)}
  </section>
}

function ProjectActions({ local, onOpen }) {
  const [open, setOpen] = useState(false)
  const trigger = useRef(null)
  function choose(action) {
    setOpen(false)
    onOpen(action)
  }
  return <div className="project-actions" onBlur={event=>{
    if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
  }} onKeyDown={event=>{
    if (open && event.key==='Escape') {
      setOpen(false)
      trigger.current.focus()
    }
  }}>
    <button ref={trigger} type="button" className="button secondary small" aria-expanded={open}
      onClick={()=>setOpen(!open)}>项目管理<ChevronDown size={14}/></button>
    {open&&<div className="project-actions-list">
      {!local&&<button type="button" onClick={()=>choose('member')}><Users size={15}/>项目成员</button>}
      <button type="button" className="danger" onClick={()=>choose('deleteProject')}><Trash2 size={15}/>删除项目</button>
    </div>}
  </div>
}

function VersionIdentity({ version, historical }) {
  const {revision, stage1_assessment:assessment, job} = version
  const reviewed = assessment?.reviewed?.result_digest
  const review = job.status==='failed' ? '核算失败' : job.status!=='done' ? '核算中'
    : !revision.reviewed_at ? '待人工复核'
    : !reviewed || reviewed!==assessment.current?.result_digest ? '复核依据待核对'
    : assessment.current.status==='verified' ? '已人工复核' : '已复核 · 差异待核对'
  return <>
    <span className="revision-identity" title={revision.id}>{historical?'历史版':'当前版'} {shortId(revision.id)}</span>
    <span className="revision-review">{review}</span>
  </>
}

function Workspace({ user, onLogout }) {
  const [projects, setProjects] = useState([])
  const [project, setProject] = useState(null)
  const [data, setData] = useState(null)
  const [tab, setTab] = useState(null)
  const [versionId, setVersionId] = useState(null)
  const [loadedVersion, setVersion] = useState(null)
  const [dialog, setDialog] = useState(null)
  const [editing, setEditing] = useState(null)
  const [selectedRefs, setSelectedRefs] = useState([])
  const [message, setMessage] = useState(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState('')
  const [projectError, setProjectError] = useState('')
  const [versionError, setVersionError] = useState(null)
  const [savedId, setSavedId] = useState(null)
  const [projectSaving, setProjectSaving] = useState(false)
  const [projectFormError, setProjectFormError] = useState('')
  const [projectFilter, setProjectFilter] = useState('')
  const [restoreTarget, setRestoreTarget] = useState(null)
  const [feedback, setFeedback] = useState(false)
  const projectSelection = useRef(null)
  const [importingProject,setImportingProject] = useState(null)
  const moleculeInput = useRef(null)
  const projectStorageKey = 'markushlab.project.' + user.id

  const run = useCallback(async (task, success) => {
    setBusy(true); setMessage(null)
    try { const result = await task(); if (success) setMessage({type:'good', text:success}); return result }
    catch (error) {
      if (error.status === 401) onLogout()
      else if (error.name!=='AbortError') setMessage({type:'error', text:error.message})
      return null
    } finally { setBusy(false) }
  }, [onLogout])

  const openProject = useCallback((id, tab = null, versionId = null) => {
    if (projectSelection.current?.id === id) return
    projectSelection.current = {id, requested:0, applied:0}
    setProjectError(''); setVersionError(null); setSavedId(null)
    setRestoreTarget(null); setEditing(null)
    setData(null); setVersionId(versionId); setVersion(null); setSelectedRefs([])
    setProject(id); setTab(tab)
  }, [])

  const loadProjects = useCallback(async () => {
    setLoading(true)
    setListError('')
    try {
      const list = await api('/projects')
      if (!Array.isArray(list)) throw new Error('未收到项目列表。')
      setProjects(list)
      if (projectSelection.current) return
      let saved
      try {
        const stored = window.sessionStorage.getItem(projectStorageKey)
        saved = stored?.startsWith('{') ? JSON.parse(stored) : {project:stored}
      } catch { /* Use the default project. */ }
      const previous = list.find(item => item.id === saved?.project)
      if (previous) {
        const restoredTab = workspaceTabs.has(saved.tab) ? saved.tab : null
        const restoredVersion = typeof saved.versionId === 'string' ? saved.versionId : null
        openProject(previous.id, restoredTab, restoredVersion)
      } else {
        openProject(list[0]?.id ?? null)
      }
    } catch (error) {
      if (error.status===401) onLogout()
      else setListError(error.message)
    } finally { setLoading(false) }
  }, [openProject, projectStorageKey, onLogout])

  useEffect(() => { loadProjects() }, [loadProjects])

  useEffect(() => {
    if (projectSelection.current?.id !== project) return
    try {
      if (project) window.sessionStorage.setItem(projectStorageKey, JSON.stringify({project, tab, versionId}))
      else window.sessionStorage.removeItem(projectStorageKey)
    } catch { /* Navigation remains available without browser storage. */ }
  }, [project, projectStorageKey, tab, versionId])

  const refresh = useCallback(async () => {
    const selection = projectSelection.current
    if (!project || selection?.id !== project) return
    const request = ++selection.requested
    try {
      const result = await api('/projects/' + project)
      if (result?.project?.id!==project) throw new Error('返回的项目与当前选择不符。')
      if (selection === projectSelection.current && request > selection.applied) {
        selection.applied = request
        setData(result)
        setProjectError('')
      }
      return result
    } catch (error) {
      if (selection === projectSelection.current && request > selection.applied) {
        selection.applied = request
        if (error.status===401) onLogout()
        else setProjectError(error.message)
      }
      throw error
    }
  }, [project,onLogout])

  useEffect(() => {
    if (project) refresh().catch(()=>{}) // refresh also reports errors from background polling.
  }, [project, refresh])

  const fastPending = data?.jobs.some(j => (j.status === 'queued' || j.status === 'running') &&
    !['pdf_ocr', 'pdf_ai_ocr', 'upper_layering', 'total_formula_assisted', 'linked_chain_ai'].includes(j.kind))
  const pending = fastPending || data?.jobs.some(j => j.status === 'queued' || j.status === 'running') ||
    data?.documents.some(doc => doc.status === 'queued' || doc.indexing || doc.ocr_status === 'queued' || doc.ocr_status === 'running' || doc.ai_ocr_status === 'queued' || doc.ai_ocr_status === 'running')
  useEffect(() => {
    if (!project || !pending) return
    let busy = false
    const tick = () => {
      if (busy || document.hidden) return
      busy = true
      refresh().catch(()=>{}).finally(() => { busy = false })
    }
    const interval = fastPending ? 1000 : 2200
    const timer = setInterval(tick, interval)
    const onVisible = () => { if (!document.hidden) tick() }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [project, pending, fastPending, refresh])

  const activeData = data?.project.id === project
  const layeringEnabled = data?.layering_enabled === true
  const head = data?.versions.find(item => item.id === data.project.head_id)
  const latestAvailable = !layeringEnabled && head?.stage > 1
    ? data.versions.find(item => item.stage === 1 && item.batch_id === data.batch?.id)
    : head
  const selectedVersion = activeData && versionId
    ? data.versions.find(item => item.id === versionId && (layeringEnabled || item.stage === 1))
    : null
  // A failed history request must never expose another revision's controls or download URL.
  const awaitingProject = savedId && !data?.versions.some(item=>item.id===savedId)
  const currentVersion = activeData ? (versionId || (awaitingProject ? savedId : latestAvailable?.id)) : null
  const currentMeta = data?.versions.find(item=>item.id===currentVersion && (layeringEnabled || item.stage===1))
  const previous = loadedVersion && data?.versions.find(item=>item.id===loadedVersion.revision.id &&
    item.id!==currentVersion && (layeringEnabled || item.stage===1))
  const version = currentMeta && loadedVersion?.revision.id===currentVersion ? loadedVersion : null
  const versionSwitching = Boolean(currentVersion && !version)
  const unavailable = currentVersion && !currentMeta && !awaitingProject
  const revisionFailure = unavailable ? '此版本不在可查看的项目版本中。'
    : versionError && versionError.id===currentVersion ? versionError.message : ''
  const currentJobStatus = data?.jobs.find(j => j.target === currentVersion && j.kind === 'coverage')?.status
  const currentChainJobStatus = data?.jobs.find(j => j.target === currentVersion && j.kind === 'linked_chain_ai')?.status
  const [scopeRefresh,setScopeRefresh] = useState(0)
  const currentReviewed = currentMeta?.reviewed_at
  const requestedVersion = currentMeta?.id
  useEffect(() => {
    let active = true
    const selection = projectSelection.current
    if (project && requestedVersion) api('/projects/' + project + '/revisions/' + requestedVersion)
      .then(value => {
        if (!active || selection!==projectSelection.current) return
        if (value?.revision?.id!==requestedVersion || value.revision.project_id!==project) {
          throw new Error('返回的版本与当前选择不符。')
        }
        setSavedId(null)
        setVersionError(null)
        setVersion(value)
      })
      .catch(error => {
        if (!active || selection!==projectSelection.current) return
        if (error.status===401) return onLogout()
        setVersion(prior=>prior?.revision.id===requestedVersion ? null : prior)
        setVersionError({id:requestedVersion,message:error.message})
      })
    return () => { active = false }
  }, [project, requestedVersion, currentJobStatus, currentChainJobStatus, currentReviewed, scopeRefresh, onLogout])

  function retryProject() {
    setProjectError('')
    refresh().catch(()=>{})
  }

  function retryVersion() {
    if (unavailable) return retryProject()
    setVersionError(null)
    setScopeRefresh(i=>i+1)
  }

  const selectVersion = id => {
    const selected = data.versions.find(item=>item.id===id)
    if (!selected || (selected.stage>1&&!layeringEnabled)) return
    if (id===currentVersion && revisionFailure) retryVersion()
    setVersionError(null)
    setSavedId(null)
    setMessage(null)
    setVersionId(id === data?.project.head_id ? null : id)
    setTab(stageWorkspace[selected.stage])
  }
  function openStage(stage) {
    if (stage>1&&!layeringEnabled) return
    if (selectedVersion && selectedVersion.stage===1 && (stage===1 || stage===2)) {
      setTab(stageWorkspace[stage])
      return
    }
    const target = data?.versions.find(item=>item.stage===stage&&item.batch_id===data.batch?.id)
    setVersionId(target?.id===data?.project.head_id ? null : target?.id ?? null)
    setTab(stageWorkspace[stage])
  }
  function openLatest() {
    setVersionError(null)
    setVersionId(null)
    setTab(null)
  }
  async function showSavedVersion(result, success) {
    const selection=projectSelection.current
    if (selection?.id!==project) return
    setSavedId(result.revision_id)
    openLatest()
    setMessage(success ? {type:'good',text:success} : null)
    await refresh().catch(()=>{}) // Keep the saved receipt visible with the retry action.
  }
  const openEditor = (value, onSave, options) => setEditing({ value, onSave, options })
  const reviewable = user.admin || data?.project.role === 'reviewer'
  const status = data?.jobs.find(j => j.status === 'running' || j.status === 'queued')
  const phase = currentMeta?.stage ?? 1
  const progressPhase = latestAvailable?.stage ?? 1
  const allowedTab = !layeringEnabled && (tab === 'layering' || tab === 'prior') ? null : tab
  const view = allowedTab === 'review' && !layeringEnabled ? 'history' : allowedTab || stageWorkspace[phase]
  const stage1 = view==='structure' && phase===1
  const filename = currentMeta && currentMeta.batch_id!==data.batch?.id ? '历史批次' : data?.batch?.filename
  const projectFailure = listError || projectError
  const loadingError = projectFailure || revisionFailure
  const versionView = view!=='history' && view!=='materials'
  const savedNotice = savedId && '版本 '+shortId(savedId)+' 已保存，无需重复保存。'
  const hasPriorWork = layeringEnabled &&
    Boolean(data?.documents.some(item=>item.kind==='prior') || data?.versions.some(item=>item.stage===3 || item.reviewed_at))
  const openPrior = hasPriorWork ? ()=>setTab('prior') : undefined
  const hasUpperDraft = Boolean(layeringEnabled && latestAvailable &&
    data?.opinions.some(row => row.task === 'upper_layering' && row.revision_id === latestAvailable.id))
  const activeStage = view === 'prior' ? 3 : view === 'layering' ? 2 : view === 'structure' ? 1 : progressPhase
  const completedStages = new Set()
  if (progressPhase > 1 || (latestAvailable?.reviewed_at && latestAvailable.validation_status==='verified')) completedStages.add(1)
  if (progressPhase > 2 || (progressPhase === 2 && latestAvailable?.reviewed_at) || hasUpperDraft) completedStages.add(2)
  if (progressPhase === 3 && latestAvailable?.reviewed_at) completedStages.add(3)
  const stageStatus = i => i === activeStage ? 'active' : completedStages.has(i) ? 'complete' : ''

  function openProjectDialog(type) {
    setProjectFormError('')
    setDialog(type)
  }

  async function saveProjectChange(task) {
    if (projectSaving) return
    setProjectSaving(true); setProjectFormError('')
    try {
      await task()
      setDialog(null)
    } catch (error) {
      if (error.status === 401) onLogout()
      else setProjectFormError(error.message)
    } finally { setProjectSaving(false) }
  }

  function createProject(event) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const name = values.get('name').trim()
    if (!name) {
      setProjectFormError('请输入项目名称。')
      return
    }
    saveProjectChange(async () => {
      const created = await api('/projects',{method:'POST',body:{name,description:values.get('description').trim()}})
      setProjects(previous => [{id:created.id,name}, ...previous])
      openProject(created.id, 'structure')
      setMessage({type:'good',text:'项目已创建。'})
    })
  }

  function deleteProject(event) {
    event.preventDefault()
    saveProjectChange(async () => {
      await api('/projects/'+project,{method:'DELETE'})
      const remaining = projects.filter(item => item.id !== project)
      setProjects(remaining)
      openProject(remaining[0]?.id ?? null)
      setMessage({type:'good',text:'项目已删除。'})
    })
  }

  function generateDraft(body) {
    setImportingProject(project)
    run(async () => {
      await api(`/projects/${project}/imports?auto_draft=true`, {method:'POST',body})
      setVersionId(null); setTab('structure'); await refresh()
    }).finally(()=>setImportingProject(null))
  }

  function requestRestore(target) {
    if (!target || !data?.project.head_id || target.id === data.project.head_id || target.batch_id !== data?.batch?.id) return
    setProjectFormError('')
    setRestoreTarget({...target,expectedHead:data.project.head_id})
  }

  function confirmRestore(event) {
    event.preventDefault()
    if (!restoreTarget) return
    const targetId = restoreTarget.id
    saveProjectChange(async () => {
      const query=new URLSearchParams({expected_head:restoreTarget.expectedHead})
      const result=await api(`/projects/${project}/revisions/${targetId}/restore?${query}`, {method:'POST'})
      setRestoreTarget(null)
      await showSavedVersion(result,`已将历史版本 ${shortId(targetId)} 恢复为当前版本。`)
    })
  }

  const projectQuery = projectFilter.trim().toLowerCase()
  const visibleProjects = projectQuery
    ? projects.filter(item => item.name.toLowerCase().includes(projectQuery)
        || (item.owner && item.owner.toLowerCase().includes(projectQuery)))
    : projects

  return <div className="app-shell">
    <aside className="sidebar">
      <Brand/>
      <div className="project-section">
        <div className="side-label-row">
          <span className="side-label">项目</span>
          <span className="project-count" aria-label={`共 ${projects.length} 个项目`}>{projects.length}</span>
        </div>
        {projects.length >= 4 && <div className="project-search-box">
          <input type="search" className="project-search" aria-label="搜索项目"
            placeholder="搜索历史项目…" value={projectFilter}
            onChange={event => setProjectFilter(event.target.value)}/>
        </div>}
        <div className="project-list" role="listbox" aria-label="选择项目">
          {!projects.length && !listError && !loading && <p className="project-empty">尚无项目</p>}
          {projects.length > 0 && !visibleProjects.length && <div className="project-empty">
            <span>未找到匹配项目</span>
            <button type="button" className="project-clear-search" onClick={() => setProjectFilter('')}>清空筛选</button>
          </div>}
          {visibleProjects.map(item => <button key={item.id} type="button" role="option" aria-selected={item.id === project}
            aria-label={item.name} data-project={item.id}
            title={[item.name, user.admin && item.owner ? '创建人：' + item.owner : '', item.created ? '创建于 ' + dateTime(item.created) : ''].filter(Boolean).join(' · ')}
            className={'project-item' + (item.id === project ? ' selected' : '')}
            onClick={() => {
              setMessage(null)
              if (item.id===project && projectError) retryProject()
              else if (item.id===project && revisionFailure) retryVersion()
              else openProject(item.id)
            }}>
            <Folder size={15}/>
            <span className="project-text"><strong>{item.name}</strong>
              {Boolean(user.admin) && item.owner && <small>{item.owner}</small>}</span>
            {!user.admin && item.role === 'reviewer' && <em className="project-role">审核人</em>}
          </button>)}
        </div>
        <button className="side-new" disabled={loading||!!listError} onClick={() => openProjectDialog('project')}><Plus size={16}/>新建项目</button>
      </div>
      <div className="side-label nav-label">工作台</div>
      <nav aria-label="项目工作台">
        {NAV.map(item => <button key={item.id} disabled={!activeData || (item.stage===2&&!layeringEnabled)}
        onClick={() => item.stage?openStage(item.stage):setTab(item.id)}
        className={'nav-item' + (item.stage?'':' nav-secondary') + (view === item.id ? ' selected' : '')}><item.icon size={18}/>{item.label}
        {item.stage===2&&!layeringEnabled&&<small className="nav-status">开发中</small>}
        {view === item.id && <ChevronRight size={14} className="nav-arrow"/>}</button>)}</nav>
      <div className="side-footer"><span className="avatar"><UserRound size={17}/></span><div><strong title={user.username}>{user.username}</strong>
        <small>{user.local_preview ? '仅本机访问' : user.admin ? '系统管理员' : '项目成员'}</small></div>
        <button type="button" className="icon-button" aria-label="意见反馈" title="意见反馈" onClick={() => setFeedback(true)}><MessageSquare size={17}/></button>
        {!user.local_preview&&<button className="icon-button" aria-label="退出登录" onClick={() => run(async () => {
          await api('/logout',{method:'POST'}); onLogout()
        })}><LogOut size={17}/></button>}</div>
    </aside>
    <main className={'main'+(stage1?' stage1-main':'')}>
      <header className="topbar"><div className="breadcrumb"><LayoutGrid size={16}/>工作台
        <ChevronRight size={13}/><strong>{NAV.find(n => n.id === view)?.label || workspaceLabel[view]}</strong></div>
        <div className="top-actions">{loadingError ? <span className="field-error">数据未同步</span>
          : status ? !(stage1&&status.kind==='linked_chain_ai'&&status.target===version?.revision.id)&&<Busy>{status.progress}</Busy>
          : !loading && (!project || activeData) && !versionSwitching && <span className="online"><i/>工作台在线</span>}
        {project && activeData && reviewable && (stage1 ?
          <ProjectActions key={project} local={user.local_preview} onOpen={openProjectDialog}/> : <>
          {!user.local_preview&&<button className="button secondary small" onClick={() => setDialog('member')}><Users size={15}/>项目成员</button>}
          <button className="button secondary small danger" onClick={() => openProjectDialog('deleteProject')}><Trash2 size={15}/>删除项目</button>
        </>)}</div>
      </header>
      <div className="content">
      {message && <div className={'alert ' + message.type} role="status">{message.text}<button className="icon-button" aria-label="关闭通知" onClick={() => setMessage(null)}><X size={17}/></button></div>}
      {projectFailure&&<div className="alert error load-problem" role="alert">
        <span>{savedNotice}{listError?'项目列表加载失败':activeData?'项目刷新失败':'项目加载失败'}。{projectFailure}</span>
        <button type="button" className="button secondary small" onClick={listError?loadProjects:retryProject}>重试</button>
      </div>}
      {projectFailure&&!activeData ? null : loading || (project && !activeData) ? <div className="loading"><Busy>正在加载项目…</Busy></div> : !project ?
        <div className="welcome"><div className="welcome-mark"><FlaskConical size={44}/></div>
          <h1>小分子专利工作台</h1><p>创建项目后即可导入带编号的 SMILES，查看候选通式和覆盖核算。</p>
          <button className="button primary" onClick={() => openProjectDialog('project')}><Plus size={18}/>新建项目</button></div> :
        <>
          <div className={'page-title'+(stage1?' stage1-project-title':'')}><div>
            <div className="eyebrow" title={filename}>{!stage1&&<span/>}{filename || '等待导入分子'}</div>
            <h1 title={data.project.name}>{data.project.name}</h1>
            {stage1&&version&&<VersionIdentity version={version} historical={version.revision.id!==data.project.head_id}/>}
            {data.project.description && <p>{data.project.description}</p>}</div>
            {view==='structure'&&phase===1&&!data.batch&&<div className="title-actions">
              <input ref={moleculeInput} type="file" hidden aria-label="Excel 或 CSV 分子文件" accept=".xlsx,.csv" onChange={event=>{
                const file=event.target.files[0]
                event.target.value=''
                if (file) {const form=new FormData(); form.append('file',file); generateDraft(form)}
              }}/>
              <button className="button primary" disabled={busy} onClick={() => moleculeInput.current.click()}><Upload size={17}/>{importingProject===project?'正在导入…':'导入分子'}</button>
              {importingProject===project&&<ActionStatus floating>正在导入并检查分子结构…</ActionStatus>}
            </div>}
          </div>
          {!stage1&&<div className="stage-track">{[1,2,3].map(i => <div key={i} className={'stage ' + stageStatus(i)}>
            <span className="stage-number">{i===3&&!hasPriorWork?'后续':i!==activeStage&&completedStages.has(i)?<CircleCheck size={18}/>:'0'+i}</span>
            <div><strong>{NAV.find(n=>n.stage===i)?.label || stageName[i]}</strong>
              <small>{['','通式 · R 位 · 覆盖核算',layeringEnabled?'案例 · 本案依据 · 分层建议':'功能开发中','指定材料 · 对照 · 修订'][i]}</small></div>
            {i < 3 && <ChevronRight className="stage-arrow" size={18}/>}</div>)}</div>}
          {versionView&&versionSwitching&&!projectFailure&&(revisionFailure ?
            <div className="alert error load-problem" role="alert">
              <span>{savedNotice}版本 {shortId(currentVersion)} 加载失败。{revisionFailure}</span>
              <button type="button" className="button secondary small" onClick={retryVersion}>重试</button>
              {previous ? <button type="button" className="text-button" onClick={()=>selectVersion(previous.id)}>
                返回已载入版本 {shortId(previous.id)}</button>
                : versionId && <button type="button" className="text-button" onClick={openLatest}>返回当前版本</button>}
            </div> :
            <div className="alert" role="status"><Busy>正在打开版本 {shortId(currentVersion)}…</Busy></div>)}
          {view === 'structure' && <StructureWorkspace key={project} onScopeRefresh={()=>setScopeRefresh(i=>i+1)} {...{project,data,version,versionId,versionSwitching,selectedRefs,reviewable,run,refresh,openEditor,selectVersion}}
            onLatest={openLatest} onSaved={showSavedVersion} onRestore={requestRestore} onLayering={layeringEnabled?()=>openStage(2):undefined} onPrior={openPrior}/>}
          {layeringEnabled&&view === 'layering' && !versionSwitching &&
            <Layering key={project} {...{project,data,version,selectedRefs,setSelectedRefs,reviewable,run,refresh,openEditor}}
              onLatest={openLatest} onRestore={requestRestore} onStructure={()=>openStage(1)} onHistory={()=>setTab('history')}
              onPrior={openPrior}/>}
          {layeringEnabled&&view === 'prior' && !versionSwitching &&
            <PriorArt key={project+':'+currentVersion} {...{project,data,version,selectedRefs,setSelectedRefs,reviewable,run,refresh,openEditor}}
              onLatest={openLatest} onRestore={requestRestore} onLayering={()=>openStage(2)} onHistory={()=>setTab('history')}
              onStructure={()=>setTab('structure')}/>}
          {view === 'materials' && <Materials key={project} {...{project,data,selectedRefs,setSelectedRefs,run,refresh,openEditor,reviewable}}/>}
          {view === 'review' && !versionSwitching && <Reviews key={project} {...{project,data,version,selectedRefs,reviewable,run,refresh}} onMaterials={() => setTab('materials')}/>}
          {view === 'history' && <HistoryPanel versions={data.versions} opinions={data.opinions}
            headId={data.project.head_id} layeringEnabled={layeringEnabled} onVersion={selectVersion} onReview={()=>setTab('review')}/>}
        </>}
      </div>
    </main>
    {dialog === 'project' && <Modal title="新建项目" onClose={() => {if (!projectSaving) setDialog(null)}}>
      <form className="dialog-form" onSubmit={createProject}>
        <Field label="项目名称"><input name="name" required maxLength={120} autoFocus placeholder="例如：杂环化合物专利申请"/></Field>
        <Field label="项目说明"><textarea name="description" placeholder="可选" rows={3} maxLength={600}/></Field>
        {projectFormError&&<div className="alert error" role="alert">{projectFormError}</div>}
        <button className="button primary" disabled={projectSaving}>{projectSaving?'正在创建…':'创建项目'}</button>
      </form>
    </Modal>}
    {dialog === 'deleteProject' && <Modal title="删除项目" onClose={() => {if (!projectSaving) setDialog(null)}}>
      <form className="dialog-form" onSubmit={deleteProject}>
        <p>删除「{data?.project.name}」？项目将从工作台移除，已共享的案例会撤回，原始文件和记录保留在本机。</p>
        {projectFormError&&<div className="alert error" role="alert">{projectFormError}</div>}
        <div className="modal-footer">
          <button type="button" className="button secondary" autoFocus disabled={projectSaving} onClick={() => setDialog(null)}>取消</button>
          <button type="submit" className="button destructive" disabled={projectSaving}>{projectSaving?'正在删除…':'确认删除'}</button>
        </div>
      </form>
    </Modal>}
    {restoreTarget && <Modal title="恢复历史版本" pending={projectSaving&&'正在恢复版本并重新核算…'} onClose={() => {if (!projectSaving) setRestoreTarget(null)}}>
      <form className="dialog-form" onSubmit={confirmRestore}>
        <p>确定将历史版本 <strong>{shortId(restoreTarget.id)}</strong>（{stageName[restoreTarget.stage]}）恢复为当前版本？当前版本为 {shortId(restoreTarget.expectedHead)}。</p>
        <p className="muted">系统会将该版本的通式、R 位规则和设置复制为新版本并重新核算，原有所有版本都会保留在版本记录中。</p>
        {projectFormError&&<div className="alert error" role="alert">{projectFormError}</div>}
        <div className="modal-footer">
          <button type="button" className="button secondary" autoFocus disabled={projectSaving} onClick={() => setRestoreTarget(null)}>取消</button>
          <button type="submit" className="button primary" disabled={projectSaving}>{projectSaving?'正在恢复…':'确认恢复'}</button>
        </div>
      </form>
    </Modal>}
    {dialog === 'member' && <Modal title="添加或更新项目成员" onClose={() => setDialog(null)}><form className="dialog-form" onSubmit={event => {
      event.preventDefault(); const body = Object.fromEntries(new FormData(event.currentTarget))
      run(async () => {await api('/projects/'+project+'/members',{method:'PUT',body}); setDialog(null)}, '成员权限已更新。')
    }}><Field label="现有账号"><input name="username" required autoFocus/></Field>
      <Field label="项目角色"><select name="role"><option value="editor">编辑</option><option value="reviewer">IP 审核</option></select></Field>
      <button className="button primary" disabled={busy}>{busy?'正在保存…':'保存权限'}</button></form></Modal>}
    {feedback && <FeedbackDialog page={view} admin={user.admin} onClose={() => setFeedback(false)}/>}
    {editing && <EditorErrorBoundary onClose={() => setEditing(null)}>
      <Suspense fallback={<Modal title="正在载入结构编辑器" onClose={() => setEditing(null)}><Busy>正在载入结构画板…</Busy></Modal>}>
        <StructureEditor {...editing.options} value={editing.value} onClose={() => setEditing(current=>current===editing?null:current)} onSave={async (value,checkCanvas) => {
          await editing.onSave(value,checkCanvas); setEditing(current=>current===editing?null:current)
        }}/>
      </Suspense>
    </EditorErrorBoundary>}
  </div>
}

function App() {
  const [user,setUser] = useState(undefined)
  const onLogout = useCallback(() => setUser(null), [])
  useEffect(() => { api('/me').then(setUser).catch(() => setUser(null)) }, [])
  if (user === undefined) return <div className="loading"><Busy>正在连接 MarkushLab…</Busy></div>
  return user ? <Workspace user={user} onLogout={onLogout}/> : <Login onLogin={setUser}/>
}

createRoot(document.getElementById('root')).render(<App/>)


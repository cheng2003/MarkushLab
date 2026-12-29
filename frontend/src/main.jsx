import React, { lazy, Suspense, useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ArrowRight, Eye, EyeOff, Hexagon, ShieldCheck } from 'lucide-react'
import { api, bindWorkspaceActor } from './services/api'
import { Busy, Field, Modal } from './components/WorkbenchUi'
import ErrorBoundary from './ErrorBoundary'
import './styles/global.css'
import './styles/revisionStatus.css'

const StructureEditor = lazy(() => import('./features/structure-editor/StructureEditor'))
const DesignWorkspace = lazy(() => import('./app/DesignWorkspace'))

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
function Brand() {
  return <div className="brand"><div className="brand-icon"><Hexagon size={25}/><span/></div>
    <div><strong>MarkushLab</strong></div></div>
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
      : null}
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

function App() {
  const [user,setUser] = useState(undefined)
  const onLogout = useCallback(() => {
    bindWorkspaceActor(null)
    setUser(null)
  }, [])
  const acceptUser = useCallback(value => {
    bindWorkspaceActor(value.id, value.previewSession)
    if (value?.local_only) document.documentElement.dataset.localOnly='true'
    else delete document.documentElement.dataset.localOnly
    setUser(value)
  }, [])
  useEffect(() => { api('/me').then(acceptUser).catch(() => setUser(null)) }, [acceptUser])
  if (user === undefined) return <div className="loading"><Busy>正在连接 MarkushLab…</Busy></div>
  if (!user) return <Login onLogin={acceptUser}/>
  return <Suspense fallback={<div className="loading"><Busy>正在打开工作台…</Busy></div>}>
    <DesignWorkspace key={user.id} {...{user,onLogout,StructureEditor,EditorErrorBoundary}}/>
  </Suspense>
}

createRoot(document.getElementById('root')).render(
  <ErrorBoundary>
    <App />
  </ErrorBoundary>,
)


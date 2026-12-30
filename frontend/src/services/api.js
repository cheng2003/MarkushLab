// Only this document's unsubmitted edit tickets. AI tasks and saved revisions
// have separate lifetimes. Lost connections still fall back to server expiry.
const tickets = new Map()

// Per document, never shared between tabs. The server authenticates the cookie
// and uses this optional header only to reject a changed account.
let workspaceSession = null
/** @param {string|null} actor @param {string|null} [generation] */
export function bindWorkspaceActor(actor, generation = null) {
  // A second login by the same person is still a new editing session.
  workspaceSession = actor ? { actor, generation } : null
}

export function captureWorkspaceSession() {
  const session = workspaceSession
  return () => session !== null && session === workspaceSession
}

export function workspaceHeaders() {
  return workspaceSession ? { 'X-Markush-Actor': workspaceSession.actor } : {}
}

function rememberTicket(path, id) {
  const project = path.match(/^\/projects\/[^/?]+(?=\/)/)?.[0]
  if (!project || !id) return
  tickets.set(id, {project, session:workspaceSession})
  setTimeout(()=>tickets.delete(id), 900000)
}

export function discardTicket(id) {
  const ticket = tickets.get(id)
  if (!ticket) return
  tickets.delete(id)
  const {project,session} = ticket
  if (session !== workspaceSession) return
  api(project+'/previews/discard',{method:'POST',body:{preview_id:id},keepalive:true}).catch(()=>{})
}

if (typeof window!=='undefined') window.addEventListener('pagehide', event=>{
  if (!event.persisted) for (const id of tickets.keys()) discardTicket(id)
})

/**
 * @param {string} path
 * @param {{method?: string, body?: FormData | Record<string, unknown>, signal?: AbortSignal, previewId?: string, keepalive?: boolean, cache?: RequestCache, previewGrant?: string}} [options]
 */
export async function api(
  path,
  { method = 'GET', body, signal, previewId, keepalive, cache, previewGrant = '' } = {},
) {
  // Never send a discard for a save that may have already reached the server.
  const fields = body instanceof FormData ? null : body
  if (method === 'POST' && fields?.preview_id && /\/apply(?:\?|$)/.test(path))
    tickets.delete(fields.preview_id)
  const session = workspaceSession
  const headers = workspaceHeaders()
  if (method !== 'GET') headers['X-Markush-Request'] = '1'
  if (previewId) headers['X-Markush-Preview'] = previewId
  if (
    (fields?.use_model && /\/drawing\/(agent|learn)$/.test(path)) ||
    path.endsWith('/preview-permission') ||
    /\/workspace\/formulas(?:\?|$)/.test(path)
  ) {
    Object.assign(headers, { 'X-Markush-Preview-Session': session?.generation || 'missing' })
    if (previewGrant && fields?.use_model && !fields.consent) {
      Object.assign(headers, { 'X-Markush-Preview-Grant': previewGrant })
    }
  }
  if (body && !(body instanceof FormData)) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api' + path, {
    method, headers, signal, keepalive, cache, body: body instanceof FormData ? body : body ? JSON.stringify(body) : undefined,
  })
  const data = await response.json().catch(() => ({}))
  // Do not hand old results or errors to a different login in this tab.
  if (session && session !== workspaceSession) throw new DOMException('登录状态已变化。', 'AbortError')
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('；') : data.detail
    const message = typeof detail === 'string' ? detail : detail?.message
    const error = new Error(message || '请求失败，请稍后重试。')
    error.status = response.status
    error.detail = detail
    if (detail?.code==='stage1_confirmation_required') rememberTicket(path, detail.preview_id)
    throw error
  }
  if (['/me', '/login', '/mailbox-login', '/register'].includes(path) && data?.id) {
    Object.defineProperty(data, 'previewSession', {
      value: response.headers?.get?.('X-Markush-Preview-Session'),
    })
  }
  if (data?.preview_id) rememberTicket(path, data.preview_id)
  // A merge preview issues a separate ticket for every usable choice.
  if (path.endsWith('/workspace/merge')) {
    for (const choice of data?.choices || []) rememberTicket(path, choice.preview_id)
  }
  return data
}

export const structureUrl = (smiles, atoms, monochrome, xSites, substituent, ownership) => '/api/structure?smiles=' + encodeURIComponent(smiles)
  + (monochrome ? '&monochrome=true' : '')
  + (xSites === 1 ? '&x1=true' : xSites ? '&x_sites=' + xSites : '')
  + (substituent ? '&substituent=true' : '')
  + (ownership?.atoms?.length ? '&fragment=' + ownership.atoms.join(',') : '')
  + (ownership?.attachments?.length ? '&anchors=' + ownership.attachments.join(',') : '')
  + (atoms?.length ? '&highlight=' + atoms.join(',') : '')
export const revisionWordUrl = (root, id) =>
  '/api' + root + '/revisions/' + id + '/word?chemdraw=true&image_fallback=true'
export const fileUrl = (project, id, page) => '/api/projects/' + project + '/documents/' + id + '/original'
  + (page ? '#page=' + page : '')
export const shortId = id => id ? id.slice(0, 8) : '—'
export const dateTime = stamp => new Date(stamp * 1000).toLocaleString('zh-CN', { hour12: false })
export const sectionName = { claim: '权利要求', example: '实施例', description: '说明书', figure: '图式' }
export const kindName = { case: '参考案例', prior: '现有技术', support: '本案依据' }
export const issueName = {
  unspecified_stereo: '未标明手性或双键构型', blank_smiles: 'SMILES 为空', invalid_smiles: 'SMILES 无法解析',
  multiple_components: '含多个组分', duplicate_id: '编号重复', missing_id: '编号缺失',
  query_atom_in_input: '含虚原子', enhanced_stereo: '增强立体信息待确认',
}
export const stageName = ['', '基础 Markush', '分层拓展', '现有技术对照']


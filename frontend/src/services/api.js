// Only this document's unsubmitted edit tickets. AI tasks and saved revisions
// have separate lifetimes. Lost connections still fall back to server expiry.
const tickets = new Map()

function rememberTicket(path, id) {
  const project = path.match(/^\/projects\/[^/?]+(?=\/)/)?.[0]
  if (!project || !id) return
  tickets.set(id, project)
  setTimeout(()=>tickets.delete(id), 900000)
}

export function discardTicket(id) {
  const project = tickets.get(id)
  if (!project) return
  tickets.delete(id)
  api(project+'/previews/discard',{method:'POST',body:{preview_id:id},keepalive:true}).catch(()=>{})
}

if (typeof window!=='undefined') window.addEventListener('pagehide', event=>{
  if (!event.persisted) for (const id of tickets.keys()) discardTicket(id)
})

export async function api(path, { method = 'GET', body, signal, previewId, keepalive, cache } = {}) {
  // Never send a discard for a save that may have already reached the server.
  if (method==='POST' && body?.preview_id && /\/apply(?:\?|$)/.test(path)) tickets.delete(body.preview_id)
  const headers = method === 'GET' ? {} : { 'X-Markush-Request': '1' }
  if (previewId) headers['X-Markush-Preview'] = previewId
  if (body && !(body instanceof FormData)) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api' + path, {
    method, headers, signal, keepalive, cache, body: body instanceof FormData ? body : body ? JSON.stringify(body) : undefined,
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('；') : data.detail
    const message = typeof detail === 'string' ? detail : detail?.message
    const error = new Error(message || '请求失败，请稍后重试。')
    error.status = response.status
    error.detail = detail
    if (detail?.code==='stage1_confirmation_required') rememberTicket(path, detail.preview_id)
    throw error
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


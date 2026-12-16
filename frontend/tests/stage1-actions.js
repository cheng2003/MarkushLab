export async function confirmChange(page, response, headers) {
  if (response.status() !== 409) throw new Error('Expected a pending save, got ' + response.status())
  const { detail } = await response.json()
  if (detail?.code !== 'stage1_confirmation_required' || !detail.strict?.requires_confirmation) {
    throw new Error('Expected an impact report for this edit')
  }
  return page.request.post('/api' + detail.apply_path, {
    headers, data: { preview_id: detail.preview_id, choice: 'strict', confirmed: true },
  })
}

export async function coreEdit(page, path, options) {
  const [base, query = ''] = path.split('?')
  const params = new URLSearchParams(query)
  const suffix = params.size ? '?' + params.toString() : ''
  const preview = await page.request.post(base + '/preview' + suffix, options)
  if (!preview.ok()) return preview
  const { preview_id } = await preview.json()
  return page.request.post(base + '/apply' + suffix, {
    headers: options.headers,
    data: { preview_id, choice: 'strict', confirmed: true },
  })
}

export async function restoreRevision(page, path, options) {
  const project = path.split('/revisions/')[0]
  const state = await page.request.get(project)
  if (!state.ok()) throw new Error('Unable to read project head: ' + await state.text())
  const { project: { head_id } } = await state.json()
  return page.request.post(path + '?expected_head=' + encodeURIComponent(head_id), options)
}

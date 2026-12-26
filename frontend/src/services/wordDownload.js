import {workspaceHeaders} from './api'

// System drafts use their signed GET URL. Selected columns and manual drafts
// POST the exact digest and selection and require an explicit format receipt.
export async function downloadWordFile(url,{body,signal,filename,failure,missingFormat}) {
  const headers=workspaceHeaders()
  const options=body===undefined?{signal,headers}:{
    signal,method:'POST',headers:{...headers,'Content-Type':'application/json','X-Markush-Request':'1'},
    body:JSON.stringify(body),
  }
  const response=await fetch(url,options)
  if(!response.ok){
    const detail=(await response.json().catch(()=>({}))).detail
    throw new Error(typeof detail==='string'&&detail?detail:failure)
  }
  const format=response.headers.get('X-Markush-Word-Format')
  if(body!==undefined&&!['images','chemdraw'].includes(format))throw new Error(missingFormat)
  const blob=await response.blob()
  if(signal?.aborted)return
  if(!blob.size||blob.type.startsWith('text/')||blob.type.includes('json')){
    throw new Error('未收到有效的 Word 文件，请重试。')
  }
  const link=document.createElement('a')
  link.download=filename?filename(format):
    response.headers.get('Content-Disposition')?.match(/filename="?([\w.-]+\.docx)/i)?.[1]||'markush.docx'
  const file=URL.createObjectURL(blob)
  try {
    link.href=file
    document.body.append(link)
    link.click()
  } finally {
    link.remove()
    window.setTimeout(()=>URL.revokeObjectURL(file),30000)
  }
  return format
}

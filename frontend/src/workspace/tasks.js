import {api} from '../api'

export const pending=job=>['queued','running'].includes(job?.status)

// One in-flight read per effect. Cleanup also invalidates a response that
// finished fetching just before the project, batch or revision changed.
export function poll(read,onError,{delay=0,interval=850}={}) {
  const ctl=new AbortController()
  const {signal}=ctl
  let timer
  async function tick(){
    try {
      const again=await read(signal)
      if(again&&!signal.aborted)timer=setTimeout(tick,interval)
    } catch(error){
      if(!signal.aborted)onError(error)
    }
  }
  timer=setTimeout(tick,delay)
  return ()=>{ctl.abort();clearTimeout(timer)}
}

export async function readJob(root,id,kind,target,signal) {
  const job=await api(root+'/jobs/'+id,{signal})
  if(job.id!==id||job.kind!==kind||job.target!==target)
    throw new Error('任务与当前项目内容不一致，请重新读取项目。')
  return job
}

export function restoreRevision(root,target,head,keep=false) {
  const query=new URLSearchParams({expected_head:head})
  if(keep)query.set('keep_text','true')
  return api(root+'/revisions/'+target+'/restore?'+query,{method:'POST'})
}

export function requestFormula(path,mode,instruction='') {
  if(mode==='assist')
    return api(path+'/assist',{method:'POST',body:{confirmed:true,instruction:instruction.trim()}})
  const query={start:'',deep:'?deep=true',refresh:'?refresh=true'}
  if(!Object.hasOwn(query,mode))throw new Error('请选择通式生成方式。')
  return api(path+query[mode],{method:'POST'})
}

export async function readFormula(path,id,signal) {
  const result=await api(path,{signal})
  if(result.job_id!==id)throw new Error('通式方案已更新，请刷新后查看。')
  return result
}

export function formulaStatus(version,job=version?.total_formula_job) {
  if(!version)return '首稿前可在「全自动生成」中选择「优先生成单一通式」。如需整稿深度分析，请先采用整套分组或保存基础稿。整套分组建稿后，精确覆盖至少两种结构时会自动搜索单一通式。'
  if(version.job.status==='failed')return '基础稿核算失败，请先重新核算。'
  const outcome=version.job.result
  if(!outcome)return '基础稿正在核算，完成后才能判断能否搜索单一通式。'
  if(!outcome.exact)return '请先核对基础稿，达到精确覆盖后可搜索单一通式。'
  if(outcome.generated_count<2)return '当前批次只有一种结构，无需生成单一通式。'
  if(pending(job))return '正在搜索整稿单一通式，结果不会自动替换当前稿。'
  if(job?.status==='failed')return job.error||'搜索未完成，可重新发起。'
  if(job?.status==='done')return '搜索已完成，请查看候选结果。'
  if(version.revision.reviewed_at)return '当前稿已审核，继续搜索前请另存可编辑基础稿。'
  return '搜索将保留当前稿。'
}

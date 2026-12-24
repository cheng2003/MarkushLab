import {pending} from '../../../services/workspaceRequests.js'

// UI goals and persisted job types are different. The shared comparison computes
// both the initial groups and alternative cuts, even for an exact first match.
export function activeGoal(value){
  return ['series','extended'].includes(value)?value:'single'
}

function fullMatch(shelf){
  return ['found','equivalent'].includes(shelf?.status)
}

export function needsSingleSearch(job){
  return job?.status==='done'&&!fullMatch(job.result?.shelf)&&job.result?.shelf?.status!=='unnecessary'
}

function rank(item){
  if(item.rank?.length)return item.rank
  // Older comparisons had no evidence for ambiguous rows.
  const n=item.matched.length,all=n+item.ambiguous.length+item.unresolved.length
  return [n===all?0:n?2:3,-n,-n,0,-item.rings,item.outside_max||0,
    item.outside_mean||0,-item.fixed,item.variables,0]
}

export function compareDesigns(a,b){
  const left=rank(a),right=rank(b)
  for(let i=0;i<Math.max(left.length,right.length);i++){
    const difference=(left[i]??0)-(right[i]??0)
    if(difference)return difference
  }
  return 0
}

function stronger(a,b){
  const n=item=>item.verified?.length??item.matched.length
  return n(a)===n(b)?compareDesigns(a,b)<0:n(a)>n(b)
}

// A series adoption must always refer to the actual job that supplied its groups.
export function designView(goal,jobs){
  const order=goal==='extended'?['extended','single','balanced']:[goal,'balanced']
  const running=order.find(key=>pending(jobs[key]))||null
  const failed=order.find(key=>jobs[key]?.status==='failed')||null
  let completed=order.filter(key=>jobs[key]?.status==='done')
  if(goal!=='series'&&completed.some(key=>!jobs[key].legacy)){
    completed=completed.filter(key=>!jobs[key].legacy)
  }
  const source=completed[0]||running||failed||(goal==='extended'?'extended':'balanced')
  const design=jobs[source]
  const view={design,source,running,failed}
  if(goal==='series'||completed.length<2||!design?.result?.shelf)return view
  const shelves=completed.map(key=>jobs[key].result.shelf).filter(Boolean)
  const shelf=design.result.shelf
  const unique=new Map()
  for(const other of shelves){
    for(const item of other.options){
      if(!unique.has(item.id)||stronger(item,unique.get(item.id)))unique.set(item.id,item)
    }
  }
  const options=[...unique.values()].sort(compareDesigns)
  const status=shelves.find(fullMatch)?.status||
    (options[0]?.rank?.[0]===1?'ambiguous':shelf.status)
  return {...view,design:{...design,result:{...design.result,shelf:{...shelf,options,status,
    limited:shelves.some(item=>item.limited)}}}}
}

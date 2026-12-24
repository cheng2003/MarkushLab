export const labels={figures:'通式结构图',definition:'完整通式定义',actual:'指定变量的实际取值',layers:'取代基分层定义',
  maximum:'上位范围',preferred:'优选实施方案',audit:'核对结果及结构对应表'}
export const isLayerSection=key=>['layers','maximum','preferred'].includes(key)
export const scoped=new Set(['actual','layers','maximum','preferred'])
export const toggle=(list,key)=>list.includes(key)?list.filter(item=>item!==key):[...list,key]
export const stored=(key,fallback)=>{try{return JSON.parse(sessionStorage.getItem(key))??fallback}catch{return fallback}}
export const remember=(key,value)=>{try{sessionStorage.setItem(key,JSON.stringify(value))}catch{/* current render only */}}

export function draftKey(workspace){
  return JSON.stringify(['writing',workspace.actor,workspace.root,workspace.state.batch.id])
}

// The export endpoint always includes complete definitions, but a joint
// paragraph requires every one of its columns to be selected.
export function includedBlocks(view,sections,variables){
  return view.blocks.filter(b=>sections.includes(b.section)&&
    (b.section==='definition'||b.columns.every(k=>variables.includes(k))))
}

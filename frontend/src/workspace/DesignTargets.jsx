import React from 'react'
import {Sparkles} from 'lucide-react'
import {needsSingleSearch} from './designGoals'

const targets={
  single:['优先生成单一通式','优先展示一张能还原整批的通式，其他候选可展开比较。'],
  series:['优先按系列分组','按系列分别展示母核和组内编号，可核对并采用整套分组。'],
}
const outcomes={
  equivalent:'初始通式已唯一还原全部有效输入。',
  found:'单一通式可还原全部有效输入。',
  partial:'本轮仅匹配部分输入，可核对例外或保留整套分组。',
  ambiguous:'请先确认拆分方式。',
  limited:'达到搜索上限，本轮尚未找到单一通式。',
  no_candidate:'本轮未找到合适的单一通式，仍可查看分组。',
  incomplete:'本轮未完成，仍可查看初始分组。',
}

export function DesignTargets({workspace,choice}){
  const {busy,compute,switchDesign,state:{slot,batch,version,design,designs,running,failed}}=workspace
  const extended=slot==='extended'
  const goal=extended?'single':slot
  const single=goal==='single'
  const shelf=design?.result?.shelf
  const unnecessary=single&&batch.unique<2
  const more=single&&!extended&&(!designs.single||designs.single.legacy)&&needsSingleSearch(designs.balanced)
  const hasExtension=designs.extended&&!designs.extended.legacy
  const supplement=single&&!unnecessary&&!extended&&!designs.balanced&&design?.status==='done'&&shelf?.status==='equivalent'
  return <div className="ds-targets">
    <fieldset className="ds-goals" disabled={busy}>
      <legend>生成目标</legend>
      {Object.entries(targets).map(([value,[label,description]])=><label key={value} title={description}>
        <input type="radio" name="design-goal" checked={value===goal} value={value}
          onChange={()=>switchDesign(value)}/>{label}
      </label>)}
    </fieldset>
    {version&&<small>按原始输入比较，不含稿件限定。</small>}
    {extended&&<div className="v2-row"><b>批次延长搜索</b>
      <button className="text-button" disabled={busy} onClick={()=>switchDesign('single')}>返回常规搜索</button></div>}
    {unnecessary&&<p>{batch.valid?'仅一种有效结构，可按系列分组。':'没有有效输入，请检查清单。'}</p>}
    {!design&&!unnecessary&&<button className="button primary" disabled={busy||!batch.valid}
      onClick={()=>compute(extended?'extended':'balanced')}><Sparkles size={16}/>生成候选通式</button>}
    {failed&&<><p role="alert">{designs[failed].error||'本轮计算失败。'}</p>
      <button className="button secondary" disabled={busy||!!running} onClick={()=>compute(failed)}>重试本批候选计算</button></>}
    {running&&design?.status==='done'&&<small role="status">{running==='extended'?'正在延长搜索，保留已核对的结果…':running==='single'?'正在继续寻找单一通式…':'正在补充比较不同切分…'}</small>}
    {!running&&single&&!unnecessary&&design?.legacy&&<button className="text-button" disabled={busy}
      onClick={()=>compute(extended?'extended':'single')}>按新版规则重新核对</button>}
    {single&&!running&&outcomes[shelf?.status]&&<small role="status">
      {choice?.verified?.length===batch.valid&&choice.matched.length<batch.valid?
        choice.unresolved.length?'整批均可还原，拆分位置尚未核完。':'整批均可还原，请确认拆分方式。':
        choice&&choice.matched.length<batch.valid&&['equivalent','found'].includes(shelf.status)?
        '本候选未全部还原。可展开其他候选查看完整匹配方案。':outcomes[shelf.status]}
    </small>}
    {!running&&!design?.legacy&&more&&<button className="button secondary small" disabled={busy} onClick={()=>compute('single')}>继续寻找单一通式</button>}
    {!running&&supplement&&<button className="text-button" disabled={busy} onClick={()=>compute('balanced')}>补充比较其他切分</button>}
    {slot==='single'&&shelf&&!unnecessary&&!running&&!more&&shelf.status!=='equivalent'&&
      <button className="text-button" disabled={busy} onClick={()=>hasExtension?switchDesign('extended'):compute('extended')}>
        {hasExtension?'查看延长搜索任务':'延长本批单一通式搜索'}</button>}
  </div>
}

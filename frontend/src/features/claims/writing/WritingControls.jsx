import { checkSummary } from '../../../app/workspaceStatus'
import React, { useEffect, useState } from 'react'
import { Sparkles } from 'lucide-react'
import { api } from '../../../services/api'
import { Modal } from '../../../components/WorkbenchUi'
import { labels, scoped, toggle, stored, remember } from './writingOptions'

export function VariableName({value}){
  const match=value.match(/^([RX])(\d+[a-z]?)$/)
  return match?<>{match[1]}<sup>{match[2]}</sup></>:value
}

export function ChangeText({desk,block,initial,onClose}){
  const temporary=JSON.stringify(['paragraph',desk.workspace.actor,desk.path,block.key,block.basis,desk.view.serial])
  const [draft]=useState(()=>stored(temporary,null))
  const protectDraft=draft!=null&&draft!==block.text&&initial!=null&&draft!==initial
  const [text,setText]=useState(protectDraft?draft:initial??draft??block.text)
  useEffect(()=>{remember(temporary,text)},[temporary,text])
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  async function save(action) {
    setBusy(true);setError('')
    try {
      await desk.save('/edit',{key:block.key,action,...(action==='write'?{text}:{})})
      try{sessionStorage.removeItem(temporary)}catch{}
      onClose()
    } catch(e){setError(e.message)}
    finally{setBusy(false)}
  }
  return <Modal title={block.conflict?'比较人工文字与新结构':'编辑段落'} pending={busy} onClose={()=>!busy&&onClose()}>
    <div className="wd-form">
      <b>当前系统原文</b><p>{block.system}</p>
      {block.conflict&&<><b>旧版人工文字</b><p className="wd-alert">{block.conflict.text}</p>
        <button className="text-button" onClick={()=>setText(block.conflict.text)}>复制旧文到编辑区</button></>}
      {draft!=null&&draft!==block.text&&initial==null&&<p>已恢复本标签页未提交的文字，仅保存段落后才用于导出。</p>}
      {protectDraft&&<><b>上位范围草稿示例</b><p>{initial}</p>
        <p>已保留本标签页未提交的文字。关闭窗口可取消插入。</p>
        <button type="button" className="text-button" disabled={busy} onClick={()=>setText(initial)}>确认用示例替换编辑区</button>
        <button type="button" className="text-button" disabled={busy} onClick={()=>setText(draft)}>恢复原未提交文字</button>
      </>}
      <label>人工正文<textarea aria-label="人工正文" value={text} rows="5" maxLength={20000}
        onChange={e=>setText(e.target.value)} disabled={busy}/></label>
      <small>请保留变量名、实际取值和片段标记。文字编辑不改变结构，语义需人工核对。</small>
      {error&&<p role="alert">{error}</p>}
      <div className="v2-row">
        <button className="button secondary" disabled={busy} onClick={()=>save('reset')}>采用系统原文</button>
        <button className="button primary" disabled={busy||!text.trim()} onClick={()=>save('write')}>保存段落</button>
      </div>
    </div>
  </Modal>
}

export function ScopeSummary({view,openScope,running,batch}){
  const summary=checkSummary(view)
  const excluded=view.rows.filter(row=>row.status==='excluded').length
  const pending=summary.pending==null?null:summary.pending-excluded
  const extras='清单外结构 '+(!summary.complete||view.check.extra==null?'至少 ':'')+(view.check.extra??view.check.examples)+' 个'
  return <div className="wd-coverage" aria-label="基础稿核对">
    <span>输入编号 {summary.inputs} 条{batch&&<> · 有效结构去重后 {batch.unique} 种</>}</span>
    <span>整稿还原 <b>{summary.restored??'—'} / {summary.inputs}</b></span>
    <span>系统正文覆盖 <b>{summary.covered??'—'} / {summary.inputs}</b></span>
    {view.check.skipped>0&&<span>已跳过构型提醒 {view.check.skipped} 条</span>}
    {excluded>0&&<span>已排除或撤回 {excluded} 条</span>}
    {pending!==0&&<span className="v2-warn">输入待核对 {pending??'—'} 条</span>}
    {!openScope&&!!(view.check.extra||view.check.examples)&&<span className="v2-warn">{extras}</span>}
    {openScope&&(!!(view.check.extra||view.check.examples)||!summary.complete||running)&&
      <button type="button" className="text-button ws-scope-note" onClick={openScope}>
        {!!(view.check.extra||view.check.examples)&&extras}
        {(!summary.complete||running)&&<> {!!(view.check.extra||view.check.examples)&&' · '}{running?'核算中':'组合范围尚未核完'}</>} ›
      </button>}
  </div>
}

export function Navigator({desk}){
  const {view,active,locate}=desk
  const {final}=view.check
  const affected=new Set(final.changes.flatMap(change=>change.lines)).size
  const textOnly=affected>0&&affected===final.pending&&view.rows.every(r=>['正文需人工复核','定义与核验依据一致'].includes(r.wording))
  const conflicts=view.rows.filter(r=>r.wording.startsWith('人工范围与实际值不一致'))
  return <aside className="v2-panel wd-navigation">
    <h3>通式与变量</h3>
    {Object.entries(view.engine.structures).map(([name,group])=><div key={name}>
      <div className="wd-group">{group.label} · {name}</div>
      {view.variables.filter(c=>c.group===name).map(c=><button className="wd-column" key={c.key}
        aria-pressed={c===active} onClick={()=>locate(c)}>
        <b><VariableName value={c.label}/></b><span>{c.values.length} 种</span>
      </button>)}
    </div>)}
    {!view.variables.length&&<small>本稿只有固定结构。</small>}
    <div className="wd-notes">
      {!desk.scopeView&&<ScopeSummary view={view} batch={desk.workspace.state.batch}/>}
      {!!conflicts.length&&<strong className="v2-warn">人工范围与实际值不一致 · {conflicts.length} 条</strong>}
      {final.pending>0&&<details open={conflicts.length>0}>
        <summary>{textOnly?'文字改动涉及 '+affected+' 条待复核':'正文待复核 '+final.pending+' 条'}</summary>
        {view.rows.filter(r=>r.wording!=='定义与核验依据一致').map(r=>
          <p key={r.line}>{r.id||'行 '+r.line} · {r.wording}</p>)}
      </details>}
      {final.changes.map(c=><button key={c.key} className="text-button" onClick={()=>{
        const b=view.blocks.find(b=>b.key===c.key)
        if(b)desk.edit(b)
      }} disabled={view.reviewed}>{labels[c.section]}已改{textOnly&&final.changes.length===1?' · 查看':' · 涉及 '+c.lines.length+' 条'}</button>)}
      {desk.scopeView&&!!final.changes.length&&<small>覆盖按系统正文计算。</small>}
      {!desk.scopeView&&desk.selected.length<view.variables.length&&desk.sections.some(s=>scoped.has(s)||s==='audit')&&
        <small>仅导出所选变量，覆盖统计按整稿计算。</small>}
    </div>
  </aside>
}

export function Assist({desk,column}){
  const [response,setResponse]=useState(null)
  const [waiting,setWaiting]=useState(false)
  const [error,setError]=useState('')
  const maximum=desk.view.blocks.find(b=>b.section==='maximum'&&b.columns.includes(column.key))
  async function ask(){
    setError('');setWaiting(true)
    try{
      setResponse(await api(desk.path+'/suggest',{method:'POST',body:{variable:column.key,digest:desk.view.digest}}))
    } catch(e){setError(e.message)}
    finally{setWaiting(false)}
  }
  const pool=response?.choices||column.additions
  return <div className="wd-suggest">
    <h3>上位表述示例用语</h3>
    <small>可能与原有取值重合，仅供撰写参考。</small>
    <div className="wd-tags">{pool.map(name=><span key={name}>{name}</span>)}</div>
    {desk.view.agent&&<>
      <button className="button ai" disabled={waiting} onClick={ask}><Sparkles size={15}/>
        {waiting?'AI 正在比较…':'请 AI 筛选示例用语'}</button>
      <small>发送类别名称、出现次数和候选名称，不发送结构图、编号或正文。</small>
    </>}
    {error&&<p role="alert">{error}</p>}
    {response&&<p>AI 建议 · {response.reason}</p>}
    {maximum&&<button className="text-button" disabled={desk.view.reviewed} onClick={()=>
      desk.edit(maximum,maximum.text+'在另一些实施方案中，'+column.label+'可选自'+pool.slice(0,3).join('、')+'。')}>插入上位范围草稿</button>}
  </div>
}

export function ExportSettings({desk}){
  const {view,sections,variables,selected,selectSections,selectVariables}=desk
  const hasVariables=sections.some(s=>scoped.has(s)||s==='audit')
  const pickable=key=>key==='actual'?!!view.variables.length:!scoped.has(key)||view.blocks.some(b=>b.section===key)
  return <>
    <div className="v2-row"><h3>内容选择</h3>
      <button className="text-button" onClick={()=>{selectSections(['actual']);selectVariables([desk.active.key])}}
        disabled={!desk.active}>仅选 {desk.active&&desk.variableName(desk.active)} 实际取值</button></div>
    <div className="wd-options">
      {Object.entries(labels).filter(([key])=>desk.available(key)).map(([key,title])=><label key={key}>
        <input type="checkbox" checked={sections.includes(key)} disabled={!pickable(key)}
          onChange={()=>selectSections(toggle(sections,key))}/>{title}</label>)}
    </div>
    {hasVariables&&!!view.variables.length&&<>
      <div className="v2-row"><b>选中 {selected.length} 个变量</b>
        <button className="text-button" onClick={()=>selectVariables(selected.length===view.variables.length?[]:view.variables.map(c=>c.key))}>
          {selected.length===view.variables.length?'清空选择':'选择全部变量'}</button></div>
      <div className="wd-options wd-picks">{view.variables.map(c=><label key={c.key}>
        <input type="checkbox" checked={variables.includes(c.key)} onChange={()=>selectVariables(toggle(variables,c.key))}/>
        {view.engine.structures[c.group].label} · {c.label} · {c.values.length} 种
        {c.values.some(v=>v.pending.length>0)&&<small className="v2-warn">待核对</small>}</label>)}</div>
      {sections.includes('definition')&&selected.length<view.variables.length&&<small>完整通式定义仍包含全部位点。</small>}
    </>}
    <label className="wd-format">结构格式
      <select aria-label="Word 结构格式" value={desk.format} onChange={e=>desk.setFormat(e.target.value)}>
        <option value="images">图片版 Word</option>
        <option value="chemdraw" disabled={!view.word_available}>ChemDraw 对象{!view.word_available?'（本机不可用）':''}</option>
      </select>
    </label>
    <div className="wd-proof">
      <b>导出前核对</b>
      {view.check.final.changes.filter(c=>sections.includes(c.section)&&(c.section==='definition'||
        c.columns.every(k=>variables.includes(k)))).map(c=><small className="v2-warn" key={c.key}>
        本次所选{labels[c.section]}有人工改动，涉及 {c.lines.length} 条输入
      </small>)}
      {hasVariables&&<span>{selected.length} 个变量 · {selected.reduce((n,c)=>n+c.values.length,0)} 种取值（各变量分别计数）</span>}
      {hasVariables&&selected.map(c=>{
        const ids=[...new Set(c.values.flatMap(v=>v.pending))]
        if(c.values.length&&!ids.length)return null
        const label=view.engine.structures[c.group].label+' · '+c.label+' · '+c.values.length+' 种'
        return ids.length>8?<details className="v2-warn" key={c.key}>
          <summary>{label} · 待复核 {ids.length} 条</summary><small>{ids.join('、')}</small>
        </details>:<small key={c.key}>{label}
          {!c.values.length?' · 缺少实际值':ids.length?' · 待复核 '+ids.join('、'):''}
        </small>
      })}
      {view.check.final.pending>0&&<strong className="v2-warn">整稿正文待复核 {view.check.final.pending} 条</strong>}
      {sections.includes('audit')&&sections.length>1&&<small>核对附表另起一页。</small>}
      <button className="text-button" disabled={desk.busy||!!view.variables.length&&!variables.length} onClick={e=>desk.download(e,['audit'])}>导出正文核对表</button>
      {sections.includes('audit')&&sections.length>1&&<button className="text-button" disabled={desk.busy}
        onClick={e=>desk.download(e,sections.filter(k=>k!=='audit'))}>只导出正文，不含核对表</button>}
    </div>
  </>
}

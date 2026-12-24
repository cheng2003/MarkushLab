import React, { useState } from 'react'
import { Mol } from '../../components/WorkbenchUi'
import './CanvasSelection.css'

export function selectionKey(editor) {
  const {atoms, bonds} = editor.selection() || {}
  return JSON.stringify([atoms,bonds])
}

// Ketcher IDs can have gaps after edits. Confirm a one-to-one correspondence
// with the exported V3000 order, including the Y-axis flip, before sending IDs.
export function selectedSites(editor, molfile, cutBond) {
  const {atoms, bonds} = editor.struct()
  const selection = editor.selection() || {}
  const edge = cutBond && selection.bonds?.length===1 && bonds.get(selection.bonds[0])
  if (cutBond && !edge) throw new Error('请使用选择工具，点击一条环外单键。')
  if (!cutBond && !selection.atoms?.length) throw new Error('请使用框选或套索工具，先选中一段结构。')
  const block = molfile.split('M  V30 BEGIN ATOM')[1]?.split('M  V30 END ATOM')[0] || ''
  const coords = Array.from(block.matchAll(/^M  V30 (\d+) (?:"[^"]+"|\S+)\s+(\S+)\s+(\S+)/gm),
    ([,id,x,y])=>({id:Number(id),x:Number(x),y:Number(y)}))
  if (coords.length!==atoms.size || coords.length<2 || coords.length>1000 || coords.some((p,i)=>p.id!==i+1)) {
    throw new Error('请在一张含 2～1000 个原子的分子图上操作。若有多个结构，请只保留要编辑的分子。')
  }
  const indices = new Map()
  const used = new Set()
  atoms.forEach((atom,aid)=>{
    const matches = coords.filter(p=>Math.abs(atom.pp.x-p.x)<.002 && Math.abs(atom.pp.y+p.y)<.002)
    if (matches.length!==1 || used.has(matches[0].id)) {
      throw new Error('部分原子重叠或坐标已变化，无法可靠定位选区。请整理画布后重新框选。')
    }
    indices.set(aid,matches[0].id-1)
    used.add(matches[0].id)
  })
  const chosen = (edge ? [edge.begin,edge.end] : selection.atoms).map(aid=>indices.get(aid))
  if (chosen.includes(undefined)) throw new Error('未找到部分选中原子，请重新选择。')
  return {molfile,atom_count:coords.length,...(edge ? {bond:chosen} : {atoms:chosen})}
}

export function SelectionTools({action,empty,representativeId, onPreview, preview, onApply, onCancel, onRestore, count, canMerge,
                                pins, onUnpin, onSavePins, batch}) {
  if (preview) return <div className="canvas-selection-preview" role="group" aria-label="选区预览">
    <strong>选择要载入画布的结构</strong>
    {preview.options.map(option=><div key={option.core}>
      {option.merged&&<span>将 {option.merged.join('、')} 和选区内的骨架合并为 {option.labels[0]}。
        原位取值将不再单列，请重新预览并检查改动后另存。</span>}
      <Mol smiles={option.core} xSites={count} compact monochrome alt={'选区预览 '+option.labels.join('、')}/>
      <button type="button" className="button secondary small" onClick={()=>onApply(option)}>
        {preview.options.length>1 ? '保留此侧（'+option.atoms+' 个原子）'
          : option.merged ? '确认合并为 '+option.labels[0]
          : preview.label ? '设为 '+preview.label : '使用此母核'}
      </button>
    </div>)}
    <button type="button" className="text-button" onClick={onCancel}>取消预览</button>
  </div>
  return <div className="canvas-selection-tools">
    <strong>{representativeId ? '代表分子 '+representativeId : '指定保留结构'}</strong>
    <span>用框选或套索选择母核，系统在边界单键补 R 位。也可点击一条键选择保留哪侧。</span>
    <div className="chips">
      <button type="button" className={action.multiple&&!action.bond?'button primary small':'chip'} disabled={empty} onClick={()=>onPreview()}>将选中结构设为母核</button>
      <button type="button" className={action.bond?'button primary small':'chip'} onClick={()=>onPreview({cutBond:true})}>从选中的化学键断开</button>
      {onUnpin&&(batch||onSavePins)&&<button type="button" className={action.multiple&&!action.bond?'button secondary small':'chip'} onClick={()=>onPreview({pin:true})}
        title="只固定选中的原子和内部连接，允许继续修改外围">固定选中骨架</button>}
      {canMerge&&<button type="button" className="chip" title="一起框选至少两个编号 R 位及其相连骨架"
        onClick={()=>onPreview({merge:true})}>合并选中 R 位</button>}
    </div>
    {!!pins?.length&&<div className="canvas-pins">
      <span>已选 {pins.length} 处。{batch?'保存整批时锁定图中高亮部分。外围仍可调整。'
        :onSavePins?'另存后会保留高亮部分，原稿保持不变。':'图已修改，请先取消选区锁定并保存新图。'}</span>
      {pins.map((item,i)=><div key={i}>
        <Mol smiles={item.core} xSites={item.x_sites} atoms={item.atoms} compact alt={'待固定的骨架 '+(i+1)}/>
        <button type="button" className="text-button" onClick={()=>onUnpin(i)}>取消选区 {i+1} 的锁定</button>
      </div>)}
      {onSavePins&&<button type="button" className="button secondary small" onClick={onSavePins}>
        固定选中骨架并另存版本
      </button>}
    </div>}
    {onRestore&&<button type="button" className="text-button" onClick={onRestore}>还原上次选区操作</button>}
  </div>
}

const xOptions=['CH/N','C/N','O/S','N/O','C/O','C/N/O/S']
export function AtomChoices({choices,action,onSetR,onDeleteR,onAdd,onRemove,removed,onRestore}) {
  const [preferred,setOptions] = useState('')
  const available=xOptions.filter(value=>!action.element||
    value.split('/').some(v=>(v==='CH'?'C':v)===action.element))
  const options=available.includes(preferred)?preferred:available[0]
  const count = Object.keys(choices).length
  return <div className="canvas-selection-tools">
    {action.removable&&<button type="button" className="button secondary small" onClick={onDeleteR}>
      删除 {action.removable} 及连接键</button>}
    {!!action.nextR&&<button type="button" className="button primary small" onClick={onSetR}>设为 R{action.nextR}</button>}
    <strong>{action.x?'已选 X'+action.x:'点选一个原子设为 X 位'}</strong>
    {removed&&<button type="button" className="button secondary small" onClick={onRestore}>
      恢复 X{removed.number}（{removed.values.join('/')}）
    </button>}
    {!action.x&&count<12&&!!options&&<div className="chips">
      <select aria-label="新增 X 位取值" value={options} onChange={e=>setOptions(e.target.value)}>
        {available.map(value=><option key={value}>{value}</option>)}
      </select>
      <button type="button" className="chip" disabled={action.id==null||!!action.removable} onClick={()=>onAdd(count+1,options.split('/'))}>设为 X{count+1}</button>
    </div>}
    {count>0&&<>
      <span>{Object.entries(choices).map(([k,v])=>k+'='+v.join('/')).join('，')}</span>
      {action.x>0&&action.x!==count&&<small>请从末位 X{count} 开始移除，以保持编号连续。</small>}
      {(action.x===count||action.empty)&&<div className="chips">
        <button type="button" className="text-button" onClick={()=>onRemove(count)}>移除 X{count} 及其取值</button>
        {action.last&&<small>恢复为 {action.last}</small>}
      </div>}
    </>}
  </div>
}

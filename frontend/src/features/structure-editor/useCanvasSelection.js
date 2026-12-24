import { useEffect, useState } from 'react'
import { fromOneAtomDeletion } from 'ketcher-core'
import { CUSTOM_SITE_AAM_OFFSET, isScaffoldXAtom, rGroupNumberFromMask } from './ketcherCanvas'

// Only expose deletion for a single terminal R connected by one single
// bond. Ketcher's native action keeps the operation on its undo stack.
function terminalR(struct,id){
  const atom=struct.atoms.get(id)
  if(!atom)return null
  const port=atom.label==='R#'&&atom.rglabel?rGroupNumberFromMask(atom.rglabel):null
  const label=atom.alias||(port?'R'+port:atom.label)
  if(!/^R[1-9]\d*$/.test(label))return null
  const links=[]
  struct.bonds.forEach(b=>{if(b.begin===id||b.end===id)links.push(b)})
  if(links.length!==1||links[0].type!==1)return null
  const neighbor=links[0].begin===id?links[0].end:links[0].begin
  let degree=0
  struct.bonds.forEach(b=>{if(b.begin===neighbor||b.end===neighbor)degree++})
  return degree>1?label:null
}

export function useCanvasSelection({
  instance, ready, canChoose, formulaXSites, customPortsRef, setCustomVarNotice,
}) {
  const [siteAction,setSiteAction]=useState({})

  function removeTerminalR(){
    const editor=instance.current?.editor
    const {atoms=[],bonds=[]}=editor?.selection()||{}
    if(atoms.length!==1||bonds.length||atoms[0]!==siteAction.id||!siteAction.removable||
       terminalR(editor.struct(),atoms[0])!==siteAction.removable)return
    editor.selection(null)
    editor.update(fromOneAtomDeletion(editor.render.ctab,atoms[0]))
    setCustomVarNotice('已删除 '+siteAction.removable+' 及连接键，可撤销')
  }

  // Observe Ketcher's selection pipeline without modifying its event value.
  useEffect(()=>{
    const ketcher=instance.current
    if(!ready||!ketcher||!canChoose)return
    const editor=ketcher.editor
    let frame
    function sync(){
      const {atoms=[],bonds=[]}=editor.selection()||{}
      const struct=editor.struct()
      const one=atoms.length===1&&!bonds.length
      const atom=one&&struct.atoms.get(atoms[0])
      const x=isScaffoldXAtom(atom,formulaXSites)?Number(atom.aam):0
      const occupied=new Set()
      let last
      struct.atoms.forEach((a,id)=>{
        if(isScaffoldXAtom(a,formulaXSites)&&a.aam===formulaXSites)last=a
        const port=customPortsRef.current.get(id)||(a.label==='R#'&&a.rglabel?rGroupNumberFromMask(a.rglabel):0)
        if(port)occupied.add(port)
        if(a.aam>CUSTOM_SITE_AAM_OFFSET)occupied.add(a.aam-CUSTOM_SITE_AAM_OFFSET)
        const label=/^R(\d+)$/.exec(a.alias||a.label)
        if(label)occupied.add(Number(label[1]))
      })
      let nextR=0
      if(atom&&!atom.aam&&!atom.alias&&!atom.isPseudo?.()&&atom.label!=='R#'&&!atom.charge&&!atom.isotope){
        const links=[]
        struct.bonds.forEach(b=>{if(b.begin===atoms[0]||b.end===atoms[0])links.push(b)})
        if(links.length===1&&links[0].type===1){
          nextR=1
          while(occupied.has(nextR))nextR++
          if(nextR>32)nextR=0
        }
      }
      const removable=atom&&terminalR(struct,atoms[0])
      setSiteAction({removable,x,nextR,bond:bonds.length===1&&atoms.length<=2,multiple:atoms.length>1,element:atom?.label,id:one?atoms[0]:null,last:last?.label,empty:!atoms.length&&!bonds.length})
    }
    function schedule(value){
      cancelAnimationFrame(frame)
      frame=requestAnimationFrame(sync)
      return value
    }
    sync()
    editor.event.selectionChange.add(schedule)
    ketcher.changeEvent.add(schedule)
    return ()=>{
      cancelAnimationFrame(frame)
      editor.event.selectionChange.remove(schedule)
      ketcher.changeEvent.remove(schedule)
    }
  },[ready,canChoose,formulaXSites])

  return { siteAction, removeTerminalR }
}

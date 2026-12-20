import { useEffect, useRef, useState } from 'react'

function moleculeChoices(records) {
  const identifiers = new Set(records.map(item=>item.id))
  return records.map(record=>{
    if (record.id && !record.problems.includes('duplicate_id')) return {value:record.id,record}
    let value = 'row:'+record.line
    while (identifiers.has(value)) value = '_'+value
    return {value,record}
  })
}

// Resolve duplicate identifiers by source line. Canonical alignment atom
// numbers and original molecule atom numbers must never be interchanged.
export function useMoleculeTrace(source,historicalId,batchId,revisionId) {
  const [selected,setSelected]=useState(null)
  const [traceTarget,setTraceTarget]=useState(null)
  const moleculeCard=useRef(null)
  const [selectedDraftGroup,setSelectedDraftGroup]=useState(null)
  const pendingDraftGroupRef=useRef(null)
  const [highlight,setHighlight]=useState(null)
  useEffect(()=>{
    setSelected(null)
  },[historicalId,batchId])
  useEffect(()=>{
    setHighlight(null)
    setTraceTarget(null)
  },[batchId,revisionId])
  useEffect(()=>{
    if (!traceTarget || !moleculeCard.current) return
    const card=moleculeCard.current
    card.querySelector('[data-return-to-source]')?.focus({preventScroll:true})
    card.querySelector('.mol')?.scrollIntoView({block:'center'})
  },[traceTarget])
  useEffect(()=>{
    if (!revisionId) return
    setSelectedDraftGroup(pendingDraftGroupRef.current)
    pendingDraftGroupRef.current=null
  },[revisionId])
  const sourceChoices=moleculeChoices(source?.records||[])
  const choiceByLine=new Map()
  const choiceById=new Map()
  for (const choice of sourceChoices) {
    choiceByLine.set(choice.record.line, choice)
    if (choice.record.id!=null) {
      choiceById.set(choice.record.id, choiceById.has(choice.record.id) ? null : choice)
    }
  }
  function findingKey(item) {
    if (item.line!=null) {
      const choice=choiceByLine.get(item.line)
      return choice && (item.id==null || choice.record.id===item.id) ? choice.value : null
    }
    if (item.id==null) return null
    const choice=choiceById.get(item.id)
    return choice ? choice.value : null
  }
  function selectMolecule(id,line) {
    setTraceTarget(null)
    setHighlight(null)
    setSelected(line==null ? id : sourceChoices.find(choice=>choice.record.line===line)?.value)
    setSelectedDraftGroup(null)
  }
  function returnToSource() {
    const {origin,scrollY}=traceTarget
    setTraceTarget(null)
    if (origin?.isConnected && origin.getClientRects().length) {
      origin.focus({preventScroll:true})
      origin.scrollIntoView({block:'center'})
    } else window.scrollTo({top:scrollY})
  }
  function selectDraftGroup(name) {
    setSelectedDraftGroup(name); setHighlight(null); setTraceTarget(null)
  }

  function forRevision(row,traceRevision) {
    const activeTarget=traceTarget && traceTarget.line===row?.line && traceTarget.revisionId===traceRevision ? traceTarget : null
    const activeHighlight=highlight && highlight.line===row?.line && highlight.revisionId===traceRevision ? highlight : null
    function locateAssignment(id,line,alignment,originLabel='原处') {
      const choice=line==null ? choiceById.get(id) : choiceByLine.get(line)
      if (!choice || (id!=null && choice.record.id!==id)) return
      const target={line:choice.record.line,revisionId:traceRevision}
      selectMolecule(choice.value)
      if (alignment?.length) setHighlight({...target,order:'key',atoms:alignment})
      setTraceTarget({...target,originLabel,origin:document.activeElement,scrollY:window.scrollY})
    }
    return {activeTarget,activeHighlight,locateAssignment}
  }

  return {sourceChoices,selected,selectMolecule,selectedDraftGroup,selectDraftGroup,pendingDraftGroupRef,
    moleculeCard,setHighlight,returnToSource,choiceById,findingKey,forRevision}
}

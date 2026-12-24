import React, { useEffect, useImperativeHandle, useState } from 'react'
import './BatchDrawing.css'
import '../../structure-editor/CanvasSelection.css'
import { DrawingDialog } from './DrawingDialog'

// Bind every opening to this project, batch and revision. The callers own advice,
// initial suggestions and the post-save destination.
export function ProjectDrawing({batch, version, ...actions}) {
  return <BatchDrawing {...actions} batchId={batch.id} records={batch.records}
    revisionId={version?.revision.id} formulas={version?.revision.data.groups ?? []}
    structureLocks={version?.structure_locks}/>
}

export default function BatchDrawing({root,batchId,revisionId,records,formulas,openEditor,onSaved,disabled,autoAdvice,initialFormula,drawingRef,saveIdea,structureLocks,actor,resumeActor=actor,onDismiss,mode='provided'}) {
  const [opened,setOpened] = useState(null)
  const expectedHead = revisionId || null
  const source = JSON.stringify([root,batchId,expectedHead,mode])
  const blocked = disabled||!batchId||!records?.length
  const close = ()=>{
    setOpened(current=>current===opened ? null : current)
    onDismiss?.()
  }
  useEffect(()=>setOpened(current=>current?.source===source ? current : null),[source])
  useImperativeHandle(drawingRef,()=>({
    openCanvas(sample,group,pins=[],onCancel) {
      if (!blocked) setOpened({source,group,canvas:{sample,pins,onCancel}})
    },
    openBlank() {
      if (!blocked) setOpened({source})
    },
    openProgress(restore) {
      if (!blocked&&restore) setOpened({source,canvas:{restore}})
    },
    openFormula(group,match=false,pins=[]) {
      if (blocked || !group?.core) return
      setOpened(current=>current?.source===source ? current : {source,group,canvas:match?{match,pins}:null})
    },
  }),[blocked,source])
  return <>
    {opened?.source===source&&<DrawingDialog key={source} selectedFormula={opened.group} canvas={opened.canvas}
      {...{root,batchId,expectedHead,records,formulas,openEditor,disabled,autoAdvice,initialFormula,saveIdea,structureLocks,actor,resumeActor,mode}} onClose={close}
      onSaved={async (result,options)=>{
        // The old step buttons would otherwise send a cursor for the previous
        // revision between a successful apply and the workspace refresh.
        try{await onSaved(result,options)}finally{close()}
      }}/>}
  </>
}

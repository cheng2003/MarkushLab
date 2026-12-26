import { useEffect, useRef, useState } from 'react'
import { api } from '../../services/api'
import { drawingBody, exportMolfileWithAliases } from './ketcherCanvas'

// Personal canvas autosave is independent of the choices in a matching trial.
export function useCanvasDraft({
  instance, ready, canvasDraft, isBatch, choices, pins, initialDrawing, canvasVersion, customPortsRef,
}) {
  const [draftStatus,setDraftStatus] = useState('')
  const draftVersion = useRef(0)
  const savedDraftVersion = useRef(0)
  const draftSettings = useRef({choices,pins,version:0})

  useEffect(()=>{
    const ketcher=instance.current
    if(!canvasDraft||!ready||!isBatch||!ketcher)return
    let timer,active=true
    const queue=()=>{
      // A delayed load notification is not an edit. Never suppress a changed
      // X domain, pin, or an undo after the user has started editing.
      if(!draftVersion.current&&initialDrawing.current&&
          draftSettings.current.choices===choices&&draftSettings.current.pins===pins){
        try{
          if(drawingBody(ketcher)===initialDrawing.current)return
        }catch{/* An unreadable canvas still needs the normal unsaved-change guard. */}
      }
      clearTimeout(timer)
      const sequence=++draftVersion.current
      setDraftStatus('改动尚未试算 · 正在暂存…')
      timer=setTimeout(async()=>{
        const fresh=()=>active&&sequence===draftVersion.current
        try{
          const molfile=await exportMolfileWithAliases(ketcher,customPortsRef.current)
          if(!fresh())return
          if(!ketcher.editor.struct().atoms.size){
            setDraftStatus('画布已清空，原暂存仍保留')
            return
          }
          if(!molfile)throw new Error('empty')
          const receipt=await api(canvasDraft.path,{method:'PUT',body:{editor:canvasDraft.editor,sequence,
            expected_head:canvasDraft.head,mode:canvasDraft.mode,molfile,choices,pins}})
          if(receipt?.saved!==true||receipt.editor!==canvasDraft.editor||receipt.sequence!==sequence||
              receipt.expected_head!==canvasDraft.head||receipt.mode!==canvasDraft.mode)throw new Error('暂存回执不符')
          if(fresh()){
            savedDraftVersion.current=sequence
            setDraftStatus('已暂存到个人备选 · 尚未试算')
          }
        }catch(e){
          if(fresh())setDraftStatus(e.status===409?'暂存冲突 · 请检查当前稿':'这次修改未暂存 · 请检查结构或连接')
        }
      },750)
    }
    ketcher.changeEvent.add(queue)
    if(draftSettings.current.choices!==choices||draftSettings.current.pins!==pins||
        draftSettings.current.version!==canvasVersion.current)queue()
    draftSettings.current={choices,pins,version:canvasVersion.current}
    return ()=>{active=false;clearTimeout(timer);ketcher.changeEvent.remove(queue)}
  },[ready,canvasDraft,isBatch,choices,pins])

  function hasUnsavedDrawing() {
    return Boolean(canvasDraft && draftVersion.current !== savedDraftVersion.current)
  }

  return { draftStatus, hasUnsavedDrawing }
}

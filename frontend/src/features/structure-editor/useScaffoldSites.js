import { useRef, useState } from 'react'
import { fromAtomsAttrs } from 'ketcher-core'
import { isScaffoldXAtom } from './ketcherCanvas'

export function useScaffoldSites({
  instance, batchChoices, initialXSites, canvasVersion, setError, setCustomVarNotice,
}) {
  const isBatch = batchChoices !== undefined
  const [choices, setChoices] = useState(batchChoices)
  const xHistory=useRef(new WeakMap())
  const [removedX,setRemovedX]=useState(null)
  const formulaXSites = isBatch ? Object.keys(choices).length : initialXSites
  const xCountRef = useRef(formulaXSites || 0)

  // Ketcher swaps the same AtomAttr data pair on undo/redo. Track only
  // actions that change the option list, never infer it from atom numbers.
  function rememberX(action,next){
    const op=action.operations.find(o=>o.data?.attribute==='aam')
    if(!op?.data2)return
    xHistory.current.set(op.data,next)
    xHistory.current.set(op.data2,choices)
  }

  function restoreXChoices(action) {
    setRemovedX(null)
    for(const op of action?.operations||[]){
      const values=xHistory.current.get(op.data)
      if(values){
        xCountRef.current=Object.keys(values).length
        setChoices(values)
      }
    }
  }

  function applyScaffoldX(number, elements) {
    setError(''); setCustomVarNotice('')
    const ketcher = instance.current
    if (!ketcher?.editor) return
    const selectedAtoms = ketcher.editor.selection()?.atoms || []
    if (!selectedAtoms.length) {
      setError('请先在画布中点击选中 1 个骨架原子，再标记骨架 X 位。')
      return
    }
    if (selectedAtoms.length > 1) {
      setError('一次请只选中 1 个骨架原子。')
      return
    }
    const aid = selectedAtoms[0]
    const struct = ketcher.editor.struct()
    const atom = struct.atoms.get(aid)
    if (!atom) return
    const isDummySite = atom.label === 'R#' || atom.label === '*' || Boolean(atom.alias) || Boolean(atom.isPseudo?.())
    if (isDummySite) {
      setError('请先选中环上或骨架上的真实原子（不要选中 R 位）。')
      return
    }
    if (isBatch && number) {
      const allowed = elements || choices['X'+number]
      if (atom.charge || atom.isotope || !allowed?.some(v=>(v==='CH'?'C':v)===atom.label)) {
        setError('请让 X 位取值包含选中元素。暂不支持带电或同位素原子。')
        return
      }
      let conflict = false
      struct.atoms.forEach((other,otherId)=>{
        if (otherId!==aid && (other.aam===number || other.alias==='X'+number)) conflict = true
      })
      if (conflict || (atom.aam && atom.aam!==number)) {
        setError('该位置或编号已有变量。移动前请先清除原标记。')
        return
      }
    }
    if (number === 0) {
      const action = fromAtomsAttrs(ketcher.editor.render.ctab, aid, { aam: 0 }, false)
      ketcher.editor.update(action)
      setCustomVarNotice('已清除选中原子的骨架 X 标记')
      return
    }
    struct.atoms.forEach((other, otherId) => {
      if (otherId !== aid && other.aam === number) {
        const clearAction = fromAtomsAttrs(ketcher.editor.render.ctab, otherId, { aam: 0 }, false)
        ketcher.editor.update(clearAction, true)
      }
    })
    const action = fromAtomsAttrs(ketcher.editor.render.ctab, aid, { aam: number }, false)
    const next=elements&&{...choices,['X'+number]:elements}
    if (next) {
      rememberX(action,next)
      xCountRef.current=number
    }
    ketcher.editor.update(action)
    if(next)setChoices(next)
    setCustomVarNotice(`已将选中骨架原子标为 X${number}`)
  }

  function removeLastX(number) {
    const editor = instance.current?.editor
    if (!editor || !isBatch || number!==formulaXSites) return
    const {atoms=[],bonds=[]}=editor.selection()||{}
    const atom=atoms.length===1?editor.struct().atoms.get(atoms[0]):null
    if(bonds.length||(atoms.length&&(!isScaffoldXAtom(atom,number)||atom.aam!==number))){
      setError('请选择 X'+number+' 后再移除。')
      return
    }
    setError('')
    const next = {...choices}
    delete next['X'+number]
    editor.struct().atoms.forEach((atom,aid)=>{
      if (isScaffoldXAtom(atom,number) && atom.aam===number) {
        const action=fromAtomsAttrs(editor.render.ctab,aid,{aam:0},false)
        rememberX(action,next)
        editor.update(action)
        setRemovedX({version:canvasVersion.current,number,values:choices['X'+number]})
      }
    })
    xCountRef.current = number-1
    setChoices(next)
    setCustomVarNotice('已移除 X'+number+' 及其取值')
  }

  return { choices, formulaXSites, xCountRef, removedX, applyScaffoldX, removeLastX, restoreXChoices }
}

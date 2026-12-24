import { useState } from 'react'
import { fromAtomsAttrs } from 'ketcher-core'
import { CUSTOM_SITE_AAM_OFFSET, CUSTOM_VAR_PATTERN, isScaffoldXAtom, rGroupNumberFromMask } from './ketcherCanvas'

export function useCanvasAliases({
  instance, customPortsRef, isFormula, formulaXSites, isBatch, canChoose, splitSite,
  applyScaffoldX, previewSelection, setError, setCustomVarNotice,
}) {
  const [customVarInput, setCustomVarInput] = useState('')
  const [chainMin, setChainMin] = useState('1')
  const [chainMax, setChainMax] = useState('6')

  function applyCustomVar(rawName) {
    const label = (rawName ?? customVarInput).trim()
    setError(''); setCustomVarNotice('')
    if (!label) {
      setError('请先输入自定义变量名（例如 X、Y、Z、X1、Y1、R1a、Ra、Rb）。')
      return
    }
    if (!CUSTOM_VAR_PATTERN.test(label)) {
      setError('中文变量名支持环A至环Z。英文变量名以字母开头，允许字母、数字、下划线、连字符或撇号，最多 12 位。')
      return
    }
    const ketcher = instance.current
    if (!ketcher?.editor) return
    ketcher.editor.hover(null)
    const sel = ketcher.editor.selection()
    const selectedAtoms = sel?.atoms || []
    if (!selectedAtoms.length) {
      setError('请先在画布中点击选中 1 个原子或 R 位，再点击「应用到选中原子」。')
      return
    }
    if (selectedAtoms.length > 1) {
      if (canChoose) return previewSelection({label})
      setError('一次请只选中 1 个原子，避免多个位置重名。')
      return
    }
    const aid = selectedAtoms[0]
    const atom = ketcher.editor.struct().atoms.get(aid)
    if (!atom) return
    if (canChoose && !atom.alias && atom.label!=='R#' && atom.label!=='*' && !atom.isPseudo?.() &&
        /^(?:环[A-Z]|L\d*|C\d+-C\d+)$/.test(label)) {
      return previewSelection({label})
    }
    if (isFormula && formulaXSites > 0) {
      const xMatch = label.match(/^X(\d+)$/)
      if (xMatch && Number(xMatch[1]) >= 1 && Number(xMatch[1]) <= formulaXSites) {
        const isDummySite = atom.label === 'R#' || atom.label === '*' || Boolean(atom.alias) || Boolean(atom.isPseudo?.())
        if (!isDummySite) {
          applyScaffoldX(Number(xMatch[1]))
          return
        }
        setError(`${label} 是骨架原子变量，请选中骨架原子标为 ${label}，或给末端 R 位换用其他变量名（如 X${formulaXSites + 1}、Y1、Ra）。`)
        return
      }
    }
    if (isFormula && formulaXSites > 0 && atom.aam >= 1 && atom.aam <= formulaXSites) {
      setError(`该位置当前是骨架原子变量 X${atom.aam}；如需改成普通 R 位，请先点击「清除 X 标记」。`)
      return
    }
    let siteNum = customPortsRef.current.get(aid) || 0
    if (!siteNum && atom.label === 'R#' && atom.rglabel) {
      siteNum = rGroupNumberFromMask(atom.rglabel)
    } else if (!siteNum && atom.aam > CUSTOM_SITE_AAM_OFFSET) {
      siteNum = atom.aam - CUSTOM_SITE_AAM_OFFSET
    }
    if (splitSite !== null && siteNum === splitSite) {
      setError('不能改写接回主通式的波浪线端点，请选中要拆出的新支链端点。')
      return
    }
    // Reject duplicate display names across two different atoms on the canvas.
    let duplicateId = null
    const occupiedPorts = new Set()
    let portInUseByOther = false
    const rMatch = label.match(/^R([1-9]\d*)$/)
    const rNum = rMatch ? Number(rMatch[1]) : 0
    ketcher.editor.struct().atoms.forEach((other, otherId) => {
      if (otherId === aid) return
      const otherAlias = (other.alias || '').trim()
      const otherPseudo = other.isPseudo?.() ? (other.label || '').trim() : ''
      const otherR = other.label === 'R#' && other.rglabel ? rGroupNumberFromMask(other.rglabel) : 0
      const otherDisplay = otherAlias || otherPseudo || (otherR ? `R${otherR}` : '')
      if (otherDisplay === label) duplicateId = otherId
      const otherPort = customPortsRef.current.get(otherId) || otherR || (other.aam > CUSTOM_SITE_AAM_OFFSET ? other.aam - CUSTOM_SITE_AAM_OFFSET : 0)
      if (otherPort) occupiedPorts.add(otherPort)
      if (/^R[1-9]\d*$/.test(otherDisplay)) occupiedPorts.add(Number(otherDisplay.slice(1)))
      if (rNum > 0 && otherPort === rNum) portInUseByOther = true
    })
    if (duplicateId!==null) {
      let next=1
      while(occupiedPorts.has(next))next++
      // Keep the edit target selected. Adding the occupied atom to the selection
      // turns a corrected name into a multi-atom cut on the next Apply.
      ketcher.editor.hover({map:'atoms',id:duplicateId})
      setError('画布中已存在变量 '+label+'。请为选中位置换个名称，例如 R'+next+'。')
      return
    }
    const isNativeR = rNum >= 1 && rNum <= 32 && !portInUseByOther && (siteNum === 0 || siteNum === rNum)
    // Undoing a change back to the original R number must restore the
    // alias on the same port, including non-consecutive numbers.
    if (siteNum > 0) {
      customPortsRef.current.set(aid, siteNum)
    }
    const attrs = isNativeR
      ? { label: 'R#', rglabel: 1 << (rNum - 1), alias: null, aam: 0 }
      : { label: 'C', alias: label, rglabel: null, aam: 0 }
    const action = fromAtomsAttrs(ketcher.editor.render.ctab, aid, attrs, true)
    ketcher.editor.update(action)
    setCustomVarInput(label)
    setCustomVarNotice(isBatch && /^X[1-9]\d*$/.test(label)
      ? `${label} 目前是片段名称。如要限定单个原子的取值，请撤销改名后点「设为 X 位」。`
      : `已将选中位置设为 ${label}`)
  }

  function applyChainLength(minOverride, maxOverride) {
    setError(''); setCustomVarNotice('')
    const minVal = Number(minOverride ?? chainMin)
    const maxVal = Number(maxOverride ?? chainMax)
    if (!Number.isInteger(minVal) || !Number.isInteger(maxVal) || minVal < 0 || maxVal < 1 || maxVal > 20 || minVal > maxVal) {
      setError('碳链长度范围需为 0～20 的整数，且最短碳数不大于最长碳数（如 C1-C6、C0-C4）。')
      return
    }
    const ketcher = instance.current
    if (!ketcher?.editor) return
    const selectedAtoms = ketcher.editor.selection()?.atoms || []
    if (!selectedAtoms.length) {
      setError('请先在画布中点击选中两条键中间的碳原子（或末端碳），再设置碳链长度。')
      return
    }
    const aid = selectedAtoms[0]
    const struct = ketcher.editor.struct()
    const atom = struct.atoms.get(aid)
    if (canChoose && (selectedAtoms.length > 1 ||
        !(atom?.alias || atom?.label==='R#' || atom?.label==='*' || atom?.isPseudo?.()))) {
      return previewSelection({label:`C${minVal}-C${maxVal}`})
    }
    if (selectedAtoms.length > 1) {
      setError('一次请只选中 1 个碳原子节点。')
      return
    }
    const incident = []
    struct.bonds.forEach(bond => {
      if (bond.begin === aid || bond.end === aid) incident.push(bond)
    })
    if (incident.length < 1 || incident.length > 2 || incident.some(bond => bond.type !== 1)) {
      setError('可变碳链仅支持连接 1～2 条单键的节点（例如两条斜线中间的碳或末端碳）。')
      return
    }
    setChainMin(String(minVal))
    setChainMax(String(maxVal))
    applyCustomVar(`C${minVal}-C${maxVal}`)
  }

  // A whole drawing may include native R-group stamps, pasted atoms and
  // aliases. Highlight every conflicting pair before serializing the drawing.
  function checkDrawingNames() {
    if(!isFormula)return
    const editor=instance.current.editor
    const positions=new Map()
    const ports=new Set()
    editor.struct().atoms.forEach((atom,id)=>{
      const port=atom.label==='R#'&&atom.rglabel?rGroupNumberFromMask(atom.rglabel):0
      if(port)ports.add(port)
      const custom=customPortsRef.current.get(id)
      if(custom)ports.add(custom)
      const name=isScaffoldXAtom(atom,formulaXSites)?'X'+atom.aam:
        atom.alias?.trim()||(port?'R'+port:atom.isPseudo?.()?atom.label.trim():'')
      if(!name||!CUSTOM_VAR_PATTERN.test(name))return
      if(!positions.has(name))positions.set(name,[])
      positions.get(name).push(id)
    })
    const conflicts=[...positions].filter(([,ids])=>ids.length>1)
    if(!conflicts.length)return
    editor.selection({atoms:conflicts.flatMap(([,ids])=>ids)})
    let n=1
    while(positions.has('R'+n)||ports.has(n))n++
    throw new Error(conflicts.map(([label])=>label).join('、')+' 重复出现，已选中冲突位置。请修改新增位置的名称，例如 R'+n+'。')
  }

  function canApplyPreset() {
    const count = instance.current?.editor?.selection()?.atoms?.length
    return count === 1 || (canChoose && count > 0)
  }

  return {
    canApplyPreset, customVarInput, setCustomVarInput, applyCustomVar, checkDrawingNames,
    chainMin, setChainMin, chainMax, setChainMax, applyChainLength,
  }
}

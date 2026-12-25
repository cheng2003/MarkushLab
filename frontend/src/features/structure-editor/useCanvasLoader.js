import { useLayoutEffect, useRef, useState } from 'react'
import { restoreCustomPorts } from './ketcherCanvas'

async function convert(smiles, formulaXSites, isFragment, signal) {
  const response = await fetch('/api/structure/molfile?' + new URLSearchParams({
    smiles, x_sites: formulaXSites || 0, substituent: isFragment,
  }), {signal})
  if (!response.ok) {
    const {detail} = await response.json().catch(() => ({}))
    signal.throwIfAborted()
    throw new Error(typeof detail === 'string' ? detail : '无法转换当前结构，请检查 SMILES。')
  }
  const molfile = await response.text()
  // RDKit writes some numbered CXSMILES placeholders as "NOT [H]".
  // Keep the R-group records and give Ketcher the explicit R# atom type.
  return {
    text: molfile.replace(/^(M  V30 \d+ )"NOT \[H\]"(?= [^\r\n]* RGROUPS=\(1 \d+\))/gm, '$1R#'),
    customHeader: response.headers.get('X-Custom-Labels'),
  }
}

export function useCanvasLoader({
  instance, shellRef, canvasVersion, customPortsRef, useMolfile, formulaXSites, isFragment,
}) {
  const pending = useRef(null)
  const [applyingImage, setApplyingImage] = useState(false)
  useLayoutEffect(() => () => {
    pending.current?.abort()
    pending.current = null
  }, [])

  function checkCanvas(version) {
    if (!shellRef.current) throw new DOMException('编辑已结束。', 'AbortError')
    if (version !== canvasVersion.current) throw new Error('画布已修改，请按当前画法重新核对。')
  }

  async function setMolecule(smiles, version = canvasVersion.current, imageSignal) {
    checkCanvas(version)
    const ketcher = instance.current
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    // Recognition and conversion are separate requests for the same image.
    const signal = imageSignal ? AbortSignal.any([controller.signal, imageSignal]) : controller.signal
    function checkOwner() {
      signal.throwIfAborted()
      if (!shellRef.current || instance.current !== ketcher) {
        throw new DOMException('画板已切换。', 'AbortError')
      }
    }
    try {
      const converted = useMolfile ? await convert(smiles, formulaXSites, isFragment, signal) : null
      checkOwner()
      checkCanvas(version)
      const editor = ketcher.editor
      const previous = converted && editor.struct()
      // Ketcher cannot stop a native mutation once started. Keep only this
      // short phase of an image load non-interruptible, never the network wait.
      if (imageSignal) setApplyingImage(true)
      await ketcher.setMolecule(converted ? converted.text : smiles)
      checkOwner()
      if (!converted) return
      const struct = editor.struct()
      // The native promise can resolve even when the converter rejects a molecule.
      if (struct === previous || !struct.atoms.size) {
        throw new Error('SMILES 已解析，但画布未能载入结构。请检查变量标记和键型。')
      }
      restoreCustomPorts(editor, struct, converted.customHeader, customPortsRef.current)
    } finally {
      if (pending.current === controller) {
        pending.current = null
        if (imageSignal) setApplyingImage(false)
      }
    }
  }

  return {checkCanvas, setMolecule, applyingImage}
}

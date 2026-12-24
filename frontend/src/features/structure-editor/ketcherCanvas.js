import { fromAtomsAttrs, KetSerializer } from 'ketcher-core'

// Ketcher may deliver the initial change event after the canvas is ready.
// Save the actual drawing without selection state, independent of change events.
export const drawingBody = ketcher => new KetSerializer().serialize(ketcher.editor.struct())

export const CUSTOM_VAR_PATTERN = /^(?:[A-Za-z][A-Za-z0-9'_-]{0,11}|环[A-Z])$/
export const CUSTOM_SITE_AAM_OFFSET = 1000
export function isScaffoldXAtom(atom, count) {
  if (!atom || !(count > 0)) return false
  const aam = Number(atom.aam) || 0
  if (aam < 1 || aam > count) return false
  if (atom.label === 'R#' || atom.label === '*' || atom.alias || atom.isPseudo?.()) return false
  return true
}

export function showScaffoldXLabels(render, count) {
  if (!render) return () => {}
  const origUpdate = render.update

  function wrapCtab(ctab) {
    if (!ctab || ctab.__markushXWrapped) return
    const origShowAtoms = ctab.showAtoms
    ctab.showAtoms = function (...args) {
      const saved = []
      this.atomsChanged.forEach((_value, aid) => {
        const reAtom = this.atoms.get(aid)
        const atom = reAtom?.a
        if (!isScaffoldXAtom(atom, count.current)) return
        saved.push({ atom, alias: atom.alias, aam: atom.aam })
        // Render X1/X2 directly at the atom vertex (replacing element symbol & trimming bonds)
        // while keeping the underlying element and numeric AAM intact in the Ketcher model.
        atom.alias = `X${atom.aam}`
        atom.aam = 0
      })
      try {
        return origShowAtoms.apply(this, args)
      } finally {
        for (const entry of saved) {
          entry.atom.alias = entry.alias
          entry.atom.aam = entry.aam
        }
      }
    }
    ctab.__markushXWrapped = true
  }

  render.update = function (...args) {
    wrapCtab(this.ctab)
    return origUpdate.apply(this, args)
  }
  wrapCtab(render.ctab)
  return () => {
    render.update = origUpdate
  }
}

export function formatAtomLabels(paper, count) {
  const drawText = paper.text.bind(paper)
  // Change the drawing label before Ketcher measures it. The atom map stays numeric.
  paper.text = (x, y, text) => drawText(x, y, typeof text === 'string'
    ? text.replace(/(^|\n)\.(\d+)\.$/, (match, prefix, number) => {
      const value = Number(number)
      if (value > CUSTOM_SITE_AAM_OFFSET) return ''
      if (value >= 1 && value <= count.current) return `${prefix}X${value}`
      return match
    })
    : text)
}

export function rGroupNumberFromMask(rglabel) {
  const mask = Number(rglabel)
  if (!mask) return 0
  for (let idx = 0; idx < 32; idx++) {
    if (mask & (1 << idx)) return idx + 1
  }
  return 0
}

export async function exportMolfileWithAliases(ketcher, customPorts = null) {
  const molfile = await ketcher.getMolfile('v3000')
  const struct = ketcher.editor?.struct?.()
  if (!molfile || !struct?.atoms) return molfile

  const customAtoms = []
  let seq = 0
  struct.atoms.forEach((atom, aid) => {
    seq += 1
    const alias = (atom.alias || '').trim()
    const pseudo = atom.isPseudo?.() ? (atom.label || '').trim() : ''
    const customLabel = CUSTOM_VAR_PATTERN.test(alias) ? alias : (CUSTOM_VAR_PATTERN.test(pseudo) ? pseudo : '')
    if (/[^\x00-\x7f]/.test(alias || pseudo) && !CUSTOM_VAR_PATTERN.test(alias || pseudo)) {
      throw new Error('中文变量名仅支持环A至环Z，请检查画布中的标签。')
    }
    if (customLabel) {
      const savedPort = customPorts?.get(aid) || 0
      const aam = savedPort ? CUSTOM_SITE_AAM_OFFSET + savedPort : (Number(atom.aam) || 0)
      customAtoms.push({
        seq,
        label: customLabel,
        aam,
        x: Number(atom.pp?.x ?? 0),
        y: -Number(atom.pp?.y ?? 0),
      })
    }
  })
  if (!customAtoms.length) return molfile

  const lines = molfile.split(/\r?\n/)
  const atomEntries = []
  let inAtomBlock = false
  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim()
    if (trimmed === 'M  V30 BEGIN ATOM') { inAtomBlock = true; continue }
    if (trimmed === 'M  V30 END ATOM') { inAtomBlock = false; continue }
    if (!inAtomBlock) continue
    const match = lines[i].match(/^(M  V30 )(\d+) ("[^"]+"|\S+)(\s+)(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(\d+)(.*)$/)
    if (match) {
      atomEntries.push({
        lineIdx: i,
        prefix: match[1],
        idx: Number(match[2]),
        token: match[3],
        gap: match[4],
        xStr: match[5],
        yStr: match[6],
        zStr: match[7],
        x: parseFloat(match[5]),
        y: parseFloat(match[6]),
        aam: Number(match[8]),
        tail: match[9] || '',
      })
    }
  }

  const matched = new Set()
  for (const custom of customAtoms) {
    let best = null
    let bestDist = Infinity
    for (const entry of atomEntries) {
      if (matched.has(entry.lineIdx)) continue
      const dist = Math.hypot(entry.x - custom.x, entry.y - custom.y)
      if (dist < bestDist) {
        bestDist = dist
        best = entry
      }
    }
    if (!best || bestDist > 0.25) {
      best = atomEntries.find(entry => !matched.has(entry.lineIdx) && entry.idx === custom.seq) || best
    }
    if (!best) throw new Error('无法确定变量的连接位置，请检查画布。')
    matched.add(best.lineIdx)
    const aam = custom.aam || best.aam || 0
    lines[best.lineIdx] = `${best.prefix}${best.idx} "${custom.label}"${best.gap}${best.xStr} ${best.yStr} ${best.zStr} ${aam}${best.tail}`
  }
  return lines.join('\n')
}

function attachmentWave(start, end) {
  const dx=end.x-start.x, dy=end.y-start.y
  const length=Math.hypot(dx,dy)
  if (!length) return null
  const ux=dx/length, uy=dy/length
  const span=Math.min(9,length*.4)
  const bend=span*.45
  const point=(across,along=0)=>[
    start.x+.9*dx-across*uy+along*ux,
    start.y+.9*dy+across*ux+along*uy,
  ].join(',')
  return `M${point(-span)}C${point(-span*2/3,bend)} ${point(-span/3,bend)} ${point(0)}`+
    `C${point(span/3,-bend)} ${point(span*2/3,-bend)} ${point(span)}`
}

export function showFragmentAttachments(render, attachmentSites) {
  const update=render.update
  const allowed=attachmentSites?.length ? new Set(attachmentSites.map(site=>`R${site}`)) : null
  let attachments=[]

  function clear() {
    for (const {label,mark} of attachments) {
      label.style.visibility=''
      if (!mark.removed) mark.remove()
    }
    attachments=[]
  }

  function repaint() {
    clear()
    const {ctab,paper,options}=render
    const {molecule,visibleAtoms,visibleBonds}=ctab
    visibleAtoms.forEach(({a,label,color})=>{
      if (a.label!=='R#'||!/^R\d+$/.test(label?.text)||a.neighbors.length!==1) return
      if (allowed&&!allowed.has(label.text)) return
      const terminal=molecule.halfBonds.get(a.neighbors[0])
      const other=molecule.halfBonds.get(terminal?.contra)
      if (!terminal?.p||!other?.p||!visibleBonds.has(terminal.bid)) return
      const neighbor=molecule.atoms.get(terminal.end)
      if (neighbor?.label==='R#'&&neighbor.neighbors.length>1) return
      const wave=attachmentWave(other.p,terminal.p)
      if (!wave||!label.path?.node?.isConnected) return

      // Only change the rendered symbol. Ketcher keeps the numbered R-group atom.
      const mark=paper.path(wave).attr({stroke:color||'#000000','stroke-width':options.lineWidth,'stroke-linecap':'round'})
      if (options.offset) mark.translate(options.offset.x,options.offset.y)
      mark.node.setAttribute('data-fragment-attachment',label.text)
      mark.node.setAttribute('pointer-events','none')
      label.path.node.style.visibility='hidden'
      attachments.push({label:label.path.node,mark})
    })
  }

  render.update=function (...args) {
    update.apply(this,args)
    repaint()
  }
  repaint()
  return ()=>{
    render.update=update
    clear()
  }
}

export function restoreCustomPorts(editor, struct, customHeader, ports) {
  ports.clear()
  if (customHeader) {
    const pending = new Map(Object.entries(JSON.parse(customHeader)))
    const updates = []
    struct.atoms.forEach((atom, aid) => {
      const key = String(atom.aam)
      const label = pending.get(key)
      if (!label || !CUSTOM_VAR_PATTERN.test(label) || Number(key) <= CUSTOM_SITE_AAM_OFFSET) return
      pending.delete(key)
      updates.push({aid, label, port: Number(key) - CUSTOM_SITE_AAM_OFFSET})
    })
    if (pending.size) throw new Error('画布未完整载入变量名和对应位置，请重新载入通式。')
    for (const {aid,label,port} of updates) {
      ports.set(aid, port)
      // Keep the original port outside Ketcher's visible atom mapping.
      const action = fromAtomsAttrs(editor.render.ctab, aid, {
        label: 'C', alias: label, rglabel: null, aam: 0,
      }, true)
      editor.update(action, true)
    }
  }
}

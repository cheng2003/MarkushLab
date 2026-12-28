import React, { useEffect, useRef, useState } from 'react'
import { Box, LoaderCircle, Maximize2, Minimize2, X } from 'lucide-react'
import { structureUrl } from '../services/api'

const RESIZE_DIRS = ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']
const MODAL_MARGIN = 8
let openModalCount = 0
let savedBodyOverflow = ''
let savedBodyPaddingRight = ''

function lockBackgroundScroll() {
  if (openModalCount === 0) {
    savedBodyOverflow = document.body.style.overflow
    savedBodyPaddingRight = document.body.style.paddingRight
    const scrollbarWidth = window.innerWidth - document.documentElement.clientWidth
    document.body.style.overflow = 'hidden'
    if (scrollbarWidth > 0) document.body.style.paddingRight = `${scrollbarWidth}px`
  }
  openModalCount += 1
  return () => {
    openModalCount = Math.max(0, openModalCount - 1)
    if (openModalCount === 0) {
      document.body.style.overflow = savedBodyOverflow
      document.body.style.paddingRight = savedBodyPaddingRight
    }
  }
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(value, max))
}

function viewportBounds() {
  const right = window.innerWidth - MODAL_MARGIN
  const bottom = window.innerHeight - MODAL_MARGIN
  return {
    right, bottom,
    minWidth: Math.min(560, right - MODAL_MARGIN),
    minHeight: Math.min(420, bottom - MODAL_MARGIN),
  }
}

function clampBox(box, bounds = viewportBounds()) {
  const { right, bottom, minWidth, minHeight } = bounds
  const width = clamp(box.width, minWidth, right - MODAL_MARGIN)
  const height = clamp(box.height, minHeight, bottom - MODAL_MARGIN)
  return {
    width, height,
    left: clamp(box.left, MODAL_MARGIN, right - width),
    top: clamp(box.top, MODAL_MARGIN, bottom - height),
  }
}

export function Modal({ title, onClose, children, wide, captureEscape = false, adjustable = false, pending, suspended = false, closeDisabled = false }) {
  const modalRef = useRef(null)
  const dragRef = useRef(null)
  const [box, setBox] = useState(null)
  const [maximized, setMaximized] = useState(false)
  const [dragging, setDragging] = useState(false)

  useEffect(() => suspended ? undefined : lockBackgroundScroll(), [suspended])

  useEffect(() => {
    if (suspended) return
    const close = event => {
      if (event.key !== 'Escape') return
      // Let the native decision dialog handle Escape without closing the editor below it.
      if (document.querySelector('dialog.core-decision[open]')) return
      if (closeDisabled) {
        event.preventDefault()
        event.stopImmediatePropagation()
        return
      }
      // The drawing editor defers key handling and may be unmounted by onClose.
      if (captureEscape) {
        event.preventDefault()
        event.stopImmediatePropagation()
      }
      onClose()
    }
    window.addEventListener('keydown', close, captureEscape || closeDisabled)
    return () => window.removeEventListener('keydown', close, captureEscape || closeDisabled)
  }, [onClose, captureEscape, suspended, closeDisabled])

  useEffect(() => {
    if (!adjustable) return
    const timer = window.setTimeout(() => window.dispatchEvent(new Event('resize')), 40)
    return () => window.clearTimeout(timer)
  }, [adjustable, maximized, box?.width, box?.height])

  useEffect(() => {
    if (!adjustable || !box) return
    const onResize = () => setBox(prev => (prev ? clampBox(prev) : prev))
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [adjustable, Boolean(box)])

  function beginDrag(mode, event) {
    if (!adjustable || maximized || event.button !== 0 || dragRef.current) return
    if (mode === 'move' && event.target.closest('button, a, input, select, textarea')) return
    const node = modalRef.current
    if (!node) return
    event.preventDefault()
    event.currentTarget.setPointerCapture?.(event.pointerId)
    dragRef.current = {
      mode, pointer: event.pointerId, startX: event.clientX, startY: event.clientY,
      origin: clampBox(node.getBoundingClientRect()),
    }
    setDragging(true)
  }

  function moveDrag(event) {
    const drag = dragRef.current
    if (!drag || drag.pointer !== event.pointerId) return
    const { mode, startX, startY, origin } = drag
    const dx = event.clientX - startX
    const dy = event.clientY - startY
    const bounds = viewportBounds()
    const { left, top, width, height } = clampBox(origin, bounds)
    if (mode === 'move') {
      setBox(clampBox({ left: left + dx, top: top + dy, width, height }, bounds))
      return
    }

    const right = left + width
    const bottom = top + height
    const nextLeft = mode.includes('w') ? clamp(left + dx, MODAL_MARGIN, right - bounds.minWidth) : left
    const nextTop = mode.includes('n') ? clamp(top + dy, MODAL_MARGIN, bottom - bounds.minHeight) : top
    const nextRight = mode.includes('e') ? clamp(right + dx, left + bounds.minWidth, bounds.right) : right
    const nextBottom = mode.includes('s') ? clamp(bottom + dy, top + bounds.minHeight, bounds.bottom) : bottom
    setBox({ left: nextLeft, top: nextTop, width: nextRight - nextLeft, height: nextBottom - nextTop })
  }

  function endDrag(event) {
    if (dragRef.current?.pointer !== event.pointerId) return
    if (event.target?.hasPointerCapture?.(event.pointerId)) {
      event.target.releasePointerCapture(event.pointerId)
    }
    dragRef.current = null
    setDragging(false)
    window.dispatchEvent(new Event('resize'))
  }

  const sized = adjustable && (maximized || Boolean(box))
  const style = !adjustable || maximized || !box ? undefined : {
    position: 'fixed',
    left: `${box.left}px`,
    top: `${box.top}px`,
    width: `${box.width}px`,
    height: `${box.height}px`,
    maxWidth: 'none',
    maxHeight: 'none',
    margin: 0,
  }
  const modalClass = [
    'modal',
    wide ? 'wide' : '',
    adjustable ? 'adjustable' : '',
    sized ? 'sized' : '',
    maximized ? 'maximized' : '',
    dragging ? 'modal-dragging' : '',
  ].filter(Boolean).join(' ')

  return <div className={'overlay' + (adjustable ? ' overlay-adjustable' : '')} style={suspended?{display:'none'}:undefined}
    onMouseDown={event => !closeDisabled && event.target === event.currentTarget && onClose()}>
    <section ref={modalRef} className={modalClass} style={style} role={suspended?undefined:'dialog'} aria-modal={!suspended||undefined} aria-label={title}
      onPointerMove={adjustable ? moveDrag : undefined}
      onPointerUp={adjustable ? endDrag : undefined}
      onPointerCancel={adjustable ? endDrag : undefined}
      onLostPointerCapture={adjustable ? endDrag : undefined}>
      <header onPointerDown={event => beginDrag('move', event)}
        onDoubleClick={event => {
          if (adjustable && !event.target.closest('button')) setMaximized(v => !v)
        }}
        title={adjustable ? '拖动标题栏可移动窗口，双击可最大化/还原' : undefined}>
        <h2>{title}</h2>
        {pending&&<ActionStatus>{pending.message||pending}</ActionStatus>}
        <div className="modal-header-actions">
          {adjustable && <button type="button" className="icon-button"
            aria-label={maximized ? '还原窗口' : '最大化窗口'}
            title={maximized ? '还原窗口' : '最大化窗口'}
            onClick={() => setMaximized(v => !v)}>
            {maximized ? <Minimize2 size={18}/> : <Maximize2 size={18}/>}
          </button>}
          <button type="button" className="icon-button" aria-label="关闭" disabled={closeDisabled} title={pending?.stop?'停止等待并关闭':undefined}
            onClick={onClose}><X size={20}/></button>
        </div>
      </header>
      {children}
      {adjustable && !maximized && RESIZE_DIRS.map(dir =>
        <div key={dir} className={'modal-resize modal-resize-' + dir}
          aria-hidden="true" onPointerDown={event => beginDrag(dir, event)}/>)}
    </section>
  </div>
}

export function Badge({ children, tone = '' }) {
  return <span className={'badge ' + tone}>{children}</span>
}

export function Empty({ title, children, Icon = Box }) {
  return <div className="empty"><span className="empty-icon"><Icon size={24}/></span>
    <h3>{title}</h3>{children}</div>
}

export function Mol({ smiles, atoms, ownership, compact = false, monochrome = true, xSites = 0, substituent = false, alt,
                      onEdit, editLabel }) {
  if (!smiles) return <div className="mol empty-mol">结构待确认</div>
  const Tag = onEdit ? 'button' : 'div'
  const controls = onEdit ? {type:'button', onClick:onEdit, 'aria-label':editLabel, title:editLabel} : {}
  return <Tag className={'mol' + (compact ? ' compact' : '') + (monochrome ? ' monochrome' : '') + (onEdit ? ' mol-editable' : '')}
    {...controls}>
    <img src={structureUrl(smiles, atoms, monochrome, xSites, substituent, ownership)} alt={alt || smiles} loading="lazy"/>
  </Tag>
}

export function Busy({ children }) {
  return <span className="busy"><LoaderCircle size={16} className="spin"/>{children}</span>
}

// Keep the clock local so a long task doesn't rerender the workspace or drawing canvas.
export function ActionStatus({ children, floating = false }) {
  const [seconds,setSeconds] = useState(null)
  useEffect(()=>{
    const start = performance.now()
    const delay = window.setTimeout(()=>setSeconds(0),250)
    const timer = window.setInterval(()=>setSeconds(Math.floor((performance.now()-start)/1000)),1000)
    return ()=>{
      window.clearTimeout(delay)
      window.clearInterval(timer)
    }
  },[])
  return <span role="status" className={'action-status'+(floating?' floating':'')}>
    {seconds!==null&&<Busy>{children}
      {seconds>=2&&<span className="action-elapsed" aria-hidden="true">已用 {seconds} 秒</span>}
    </Busy>}
  </span>
}

export function Field({ label, children }) {
  return <label className="field"><span>{label}</span>{children}</label>
}

const PATENT_TOKEN_RE = /(?<![A-Za-z0-9_])(?:(C)(\d+)(?:([-–])(C?)(\d+))?|(R|X)(\d+[a-z]?))(?![A-Za-z0-9_])/g

export function formatPatentText(text, keyPrefix = '') {
  if (!text) return text
  const out = []
  let last = 0
  for (const match of text.matchAll(PATENT_TOKEN_RE)) {
    const idx = match.index
    if (idx > last) out.push(text.slice(last, idx))
    const key = keyPrefix ? `${keyPrefix}-${idx}` : idx
    if (match[1]) {
      out.push(<React.Fragment key={key}>C<sub>{match[2]}</sub>{match[3] && <>{match[3]}{match[4]}<sub>{match[5]}</sub></>}</React.Fragment>)
    } else {
      out.push(<React.Fragment key={key}>{match[6]}<sup>{match[7]}</sup></React.Fragment>)
    }
    last = idx + match[0].length
  }
  if (!out.length) return text
  if (last < text.length) out.push(text.slice(last))
  return out
}



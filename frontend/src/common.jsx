import React, { useEffect, useRef, useState } from 'react'
import { Box, LoaderCircle, Maximize2, Minimize2, X } from 'lucide-react'
import { structureUrl } from './api'

const RESIZE_DIRS = ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']

function clampBox(left, top, width, height) {
  const vw = window.innerWidth
  const vh = window.innerHeight
  const minW = Math.min(560, vw - 16)
  const minH = Math.min(420, vh - 16)
  const w = Math.max(minW, Math.min(width, vw - 16))
  const h = Math.max(minH, Math.min(height, vh - 16))
  const minLeft = Math.min(8, vw - 140)
  const maxLeft = Math.max(8, vw - 140)
  const l = Math.max(Math.min(8, -w + 140), Math.min(left, maxLeft))
  const t = Math.max(8, Math.min(top, Math.max(8, vh - 56)))
  return { left: Number.isFinite(l) ? l : minLeft, top: t, width: w, height: h }
}

export function Modal({ title, onClose, children, wide, captureEscape = false, adjustable = false }) {
  const modalRef = useRef(null)
  const [box, setBox] = useState(null)
  const [maximized, setMaximized] = useState(false)
  const [dragging, setDragging] = useState(false)

  useEffect(() => {
    const close = event => {
      if (event.key !== 'Escape') return
      // The drawing editor defers key handling and may be unmounted by onClose.
      if (captureEscape) {
        event.preventDefault()
        event.stopImmediatePropagation()
      }
      onClose()
    }
    window.addEventListener('keydown', close, captureEscape)
    return () => window.removeEventListener('keydown', close, captureEscape)
  }, [onClose, captureEscape])

  useEffect(() => {
    if (!adjustable) return
    const timer = window.setTimeout(() => window.dispatchEvent(new Event('resize')), 40)
    return () => window.clearTimeout(timer)
  }, [adjustable, maximized, box?.width, box?.height])

  useEffect(() => {
    if (!adjustable || !box) return
    const onResize = () => setBox(prev => (prev ? clampBox(prev.left, prev.top, prev.width, prev.height) : prev))
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [adjustable, Boolean(box)])

  function beginDrag(mode, event) {
    if (!adjustable || maximized || event.button !== 0) return
    if (mode === 'move' && event.target.closest('button, a, input, select, textarea')) return
    const node = modalRef.current
    if (!node) return
    event.preventDefault()
    const rect = node.getBoundingClientRect()
    const startX = event.clientX
    const startY = event.clientY
    const origin = { left: rect.left, top: rect.top, width: rect.width, height: rect.height }
    setDragging(true)

    function onMove(ev) {
      const dx = ev.clientX - startX
      const dy = ev.clientY - startY
      if (mode === 'move') {
        setBox(clampBox(origin.left + dx, origin.top + dy, origin.width, origin.height))
        return
      }
      const vw = window.innerWidth
      const vh = window.innerHeight
      const minW = Math.min(560, vw - 16)
      const minH = Math.min(420, vh - 16)
      let { left, top, width, height } = origin
      if (mode.includes('e')) width = Math.max(minW, Math.min(origin.width + dx, vw - origin.left - 8))
      if (mode.includes('s')) height = Math.max(minH, Math.min(origin.height + dy, vh - origin.top - 8))
      if (mode.includes('w')) {
        const nextWidth = Math.max(minW, Math.min(origin.width - dx, origin.left + origin.width - 8))
        left = origin.left + (origin.width - nextWidth)
        width = nextWidth
      }
      if (mode.includes('n')) {
        const nextHeight = Math.max(minH, Math.min(origin.height - dy, origin.top + origin.height - 8))
        top = origin.top + (origin.height - nextHeight)
        height = nextHeight
      }
      setBox(clampBox(left, top, width, height))
    }

    function onUp() {
      setDragging(false)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.dispatchEvent(new Event('resize'))
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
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

  return <div className={'overlay' + (adjustable ? ' overlay-adjustable' : '')}
    onMouseDown={event => event.target === event.currentTarget && onClose()}>
    <section ref={modalRef} className={modalClass} style={style} role="dialog" aria-modal="true" aria-label={title}>
      <header onPointerDown={event => beginDrag('move', event)}
        onDoubleClick={event => {
          if (adjustable && !event.target.closest('button')) setMaximized(v => !v)
        }}
        title={adjustable ? '拖动标题栏可移动窗口，双击可最大化/还原' : undefined}>
        <h2>{title}</h2>
        <div className="modal-header-actions">
          {adjustable && <button type="button" className="icon-button"
            aria-label={maximized ? '还原窗口' : '最大化窗口'}
            title={maximized ? '还原窗口' : '最大化窗口'}
            onClick={() => setMaximized(v => !v)}>
            {maximized ? <Minimize2 size={18}/> : <Maximize2 size={18}/>}
          </button>}
          <button type="button" className="icon-button" aria-label="关闭" onClick={onClose}><X size={20}/></button>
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

export function Mol({ smiles, atoms, compact = false, monochrome = false, xSites = 0, substituent = false, alt,
                      onEdit, editLabel }) {
  if (!smiles) return <div className="mol empty-mol">结构待确认</div>
  const Tag = onEdit ? 'button' : 'div'
  const controls = onEdit ? {type:'button', onClick:onEdit, 'aria-label':editLabel, title:editLabel} : {}
  return <Tag className={'mol' + (compact ? ' compact' : '') + (monochrome ? ' monochrome' : '') + (onEdit ? ' mol-editable' : '')}
    {...controls}>
    <img src={structureUrl(smiles, atoms, monochrome, xSites, substituent)} alt={alt || smiles} loading="lazy"/>
  </Tag>
}

export function Busy({ children }) {
  return <span className="busy"><LoaderCircle size={16} className="spin"/>{children}</span>
}

export function Field({ label, children }) {
  return <label className="field"><span>{label}</span>{children}</label>
}


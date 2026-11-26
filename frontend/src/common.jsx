import React, { useEffect } from 'react'
import { Box, LoaderCircle, X } from 'lucide-react'
import { structureUrl } from './api'

export function Modal({ title, onClose, children, wide, captureEscape = false }) {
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
  return <div className="overlay" onMouseDown={event => event.target === event.currentTarget && onClose()}>
    <section className={'modal ' + (wide ? 'wide' : '')} role="dialog" aria-modal="true" aria-label={title}>
      <header><h2>{title}</h2><button className="icon-button" aria-label="关闭" onClick={onClose}><X size={20}/></button></header>
      {children}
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


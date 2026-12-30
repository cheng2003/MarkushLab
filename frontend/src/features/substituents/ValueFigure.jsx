import React from 'react'
import { Mol } from '../../components/WorkbenchUi'

/** @param {{item: {value: string, ring?: {figure: string}}, alt: string}} props */
export function ValueFigure({ item, alt }) {
  return (
    <Mol
      compact
      monochrome
      substituent
      smiles={item.ring?.figure || item.value}
      alt={alt}
      atoms={undefined}
      ownership={undefined}
      onEdit={undefined}
      editLabel={undefined}
    />
  )
}

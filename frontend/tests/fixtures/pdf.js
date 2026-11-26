export function pdf(pages) {
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [' + pages.map((_,i)=>(4+2*i)+' 0 R').join(' ') + '] /Count '+pages.length+' >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ]
  pages.forEach((text,i)=>{
    const stream = text ? 'BT /F1 14 Tf 28 746 Td ('+text+') Tj ET' : ''
    objects.push('<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 3 0 R >> >> /Contents '+(5+2*i)+' 0 R >>',
      '<< /Length '+Buffer.byteLength(stream)+' >>\nstream\n'+stream+'\nendstream')
  })
  let file='%PDF-1.4\n'
  const offsets=['0000000000 65535 f ']
  objects.forEach((object,i)=>{
    offsets.push(String(Buffer.byteLength(file)).padStart(10,'0')+' 00000 n ')
    file+=(i+1)+' 0 obj\n'+object+'\nendobj\n'
  })
  file+='xref\n0 '+offsets.length+'\n'+offsets.join('\n')+'\ntrailer\n<< /Size '+offsets.length+
    ' /Root 1 0 R >>\nstartxref\n'+Buffer.byteLength(file)+'\n%%EOF\n'
  return Buffer.from(file)
}

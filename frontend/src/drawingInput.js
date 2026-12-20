export function atomChoices(text) {
  if (!text.trim()) return null
  const choices = {}
  for (const pair of text.replace(/\s/g,'').toUpperCase().split(/[;；]/)) {
    const match = /^(X[1-9]\d*)=(.+)$/.exec(pair)
    if (!match || match[2].includes('=') || /[或，,、]/.test(pair)) {
      throw new Error('取值之间用 /，不同位置之间用分号，例如 X1=CH/N；X2=O/S。')
    }
    if (Object.hasOwn(choices,match[1])) {
      throw new Error('每个 X 位只能定义一次。多位用分号分隔，如 X1=CH/N；X2=O/S。')
    }
    const values = match[2].split('/')
    if (values.some(v=>!['CH','C','N','O','S'].includes(v)) || new Set(values).size!==values.length) {
      throw new Error(match[1]+' 的选项只能使用 CH、C、N、O、S，每种只写一次。')
    }
    choices[match[1]] = values
  }
  return choices
}

export const atomText = choices => Object.entries(choices).map(([k,v])=>k+'='+v.join('/')).join('；')

export function groupAtoms(group) {
  if (!group) return ''
  const count = group.x_sites || Object.keys(group.atom_choices || {}).length || Number(!!group.x1)
  return Array.from({length:count},(_,i)=>{
    const name = 'X'+(i+1)
    return name+'='+(group.atom_choices?.[name] || ['CH','N']).join('/')
  }).join('；')
}

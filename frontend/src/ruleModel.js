export const defaultClaim = () => ({id:'C1', parent:null, title:'', text:'', groups:null, combinations:{}})
export const uniqueCombos = group => [...new Map((group.combinations ?? Object.values(group.assignments))
  .map(parts => [JSON.stringify([...parts].sort()),parts])).values()]
export const copy = value => JSON.parse(JSON.stringify(value))
export const atomSiteCount = group => group?.x_sites ?? (group?.x1 ? 1 : 0)
export const hasVariables = group => atomSiteCount(group) > 0 || /\[(?:\d+)?\*:\d+\]/.test(group.core)

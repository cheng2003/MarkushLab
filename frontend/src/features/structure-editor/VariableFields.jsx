import React from 'react'
import { Field } from '../../components/WorkbenchUi'

const CORE_PRESETS = ['X', 'Y', 'Z', 'X1', 'X2', 'X3', 'Y1', 'Ra', 'Rb', 'R1a', 'R1b', '环A', '环B']
const SPLIT_PRESETS = ['Ra', 'Rb', 'R1a', 'R1b', 'Y1', 'Y2', 'Z']
const CHAIN_PRESETS = [[1, 6], [1, 4], [1, 3], [0, 4], [2, 6]]

export default function VariableFields({
  aliases, disabled, isFormula, formulaXSites, isBatch, canChoose, splitting,
  applyScaffoldX, customVarNotice, setCustomVarNotice,
}) {
  const {
    customVarInput, setCustomVarInput, applyCustomVar, canApplyPreset,
    chainMin, setChainMin, chainMax, setChainMax, applyChainLength,
  } = aliases
  const varPresets = splitting
    ? SPLIT_PRESETS
    : isBatch ? ['L','环A','环B','Y','Z','Y1','Ra','Rb','R1a','R1b']
    : (canChoose ? ['L',...CORE_PRESETS] : CORE_PRESETS).filter(name => {
      if (!formulaXSites) return true
      const m = name.match(/^X(\d+)$/)
      return !m || Number(m[1]) > formulaXSites
    })
  return <>
    <p>{isBatch?'环上只换一个原子，用 X 位选择取值。可替换整段结构时用 R 或 L。添加末端 R 位时先画一根键。':
      canChoose ? '框选连接链或整环，点 L 或环A。选单个原子可直接改名。'
      : '先在画布选中一个原子，再应用自定义名称或点选常用标签。'}</p>
    <div className="drawing-fields">
      <Field label="自定义变量名"><input className="mono" maxLength={12}
        placeholder="例如 环A、Y1、R1a"
        value={customVarInput} disabled={disabled}
        onChange={event=>{setCustomVarInput(event.target.value); setCustomVarNotice('')}}
        onKeyDown={event=>{if (event.key==='Enter') { event.preventDefault(); applyCustomVar() }}}/></Field>
      <button type="button" className="button secondary" disabled={disabled}
        onClick={()=>applyCustomVar()}>应用到选中原子</button>
    </div>
    {customVarNotice&&<span className="custom-var-notice" role="status">{customVarNotice}</span>}
    <details className="custom-var-presets">
      <summary>常用标签</summary>
      <div className="chips">
        {varPresets.map(preset=><button type="button" key={preset} className="chip" disabled={disabled}
          onClick={()=>{
            setCustomVarInput(preset)
            if (canApplyPreset()) applyCustomVar(preset)
          }}>{preset}</button>)}
      </div>
    </details>
    {isFormula && <details className="custom-var-presets chain-length-controls">
      <summary>碳链长度（如 C1-C6）</summary>
      <p className="muted">{canChoose?'框选一段连续直碳链，设置允许的碳数。':'选中两条斜线中间的碳（或末端碳），设为可变长度直碳链。'}</p>
      <div className="chain-range-row">
        <label><span>C</span><input type="number" aria-label="最短碳数" min={0} max={20} value={chainMin}
          disabled={disabled} onChange={event=>{setChainMin(event.target.value); setCustomVarNotice('')}}/></label>
        <span className="chain-range-sep">～</span>
        <label><span>C</span><input type="number" aria-label="最长碳数" min={1} max={20} value={chainMax}
          disabled={disabled} onChange={event=>{setChainMax(event.target.value); setCustomVarNotice('')}}/></label>
        <button type="button" className="button secondary small" disabled={disabled}
          onClick={()=>applyChainLength()}>设为碳链</button>
      </div>
      <div className="chips">
        {CHAIN_PRESETS.map(([low, high]) => {
          const tag = `C${low}-C${high}`
          return <button type="button" key={tag} className="chip" disabled={disabled}
            onClick={()=>{
              setChainMin(String(low)); setChainMax(String(high))
              if (canApplyPreset()) applyChainLength(low, high)
            }}>{tag}</button>
        })}
      </div>
    </details>}
    {isFormula && formulaXSites > 0 && <div className="custom-var-presets">
      <strong>骨架 X 位</strong>
      <div className="chips">
        {Array.from({length: formulaXSites}, (_, idx) => idx + 1).map(num =>
          <button type="button" key={`X${num}`} className="chip" disabled={disabled}
            onClick={() => applyScaffoldX(num)}>标为 X{num}</button>)}
        <button type="button" className="chip" disabled={disabled}
          onClick={() => applyScaffoldX(0)}>清除 X 标记</button>
      </div>
    </div>}
  </>
}

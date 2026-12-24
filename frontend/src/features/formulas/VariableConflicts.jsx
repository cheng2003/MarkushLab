import React from 'react'
import {Mol} from '../../components/WorkbenchUi'
import {DecisionDialog} from '../revisions/RevisionSave'

function Position({point,caption}){
  if(!point)return null
  return <div><strong>{caption}</strong>
    <Mol compact smiles={point.figure} xSites={point.x_sites} substituent={point.child}
      atoms={[point.atom]} alt={caption}/>
  </div>
}

export function VariableConflicts({review,onBack,onResolve,canSplit}){
  const {conflicts,message,code}=review
  const child=code==='split_name_conflict'
  return <DecisionDialog title="变量名称已使用" onBack={onBack} className="variable-conflicts">
    <p>{message}</p>
    {conflicts.map(({name,suggestion,previous,proposed,original})=>
      <section className="anchor-example-pair" key={name}>
        <Position point={previous} caption={'原位置 · '+name}/>
        <Position point={proposed} caption={original?'待改名位置 · '+original:suggestion?'新位置 · '+name+' 改为 '+suggestion:'新位置 · '+name}/>
      </section>)}
    {child&&<p>保留原变量，按上图的子变量名拆分同组片段。确认后可先检查匹配结果。</p>}
    <div className="modal-footer">
      <button type="button" data-initial-focus className="button secondary" onClick={onBack}>返回修改</button>
      {(child||canSplit)&&<button type="button" className="button primary" onClick={onResolve}>
        {child?'确认子变量名并预览':'改为下一级拆分'}</button>}
    </div>
  </DecisionDialog>
}

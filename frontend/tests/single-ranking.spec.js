import {test,expect} from '@playwright/test'
import {compareDesigns,designView} from '../src/features/formulas/design/designGoals.js'

function option(id,{rank=[0,0,0],matched=[],ambiguous=[],unresolved=[],verified=[]}={}){
  return {id,rank,matched,ambiguous,unresolved,verified,rings:0,outside_max:0,
    outside_mean:0,fixed:0,variables:0}
}

function job(id,goal,status,options=[]){
  return {id,goal,status,result:{shelf:{status:'partial',options}}}
}

test('shared balanced and single results merge all candidates in backend rank order',()=>{
  const balanced=job('b','balanced','done',[
    option('not-first',{rank:[2,-5,0],matched:['1']}),
    option('best',{rank:[0,-10,0],matched:['1','2'],verified:['1','2']}),
  ])
  const single=job('s','single','done',[
    option('second',{rank:[1,-10,2],matched:['1','2'],verified:['1']}),
  ])
  const view=designView('single',{balanced,single})
  expect(view.design.result.shelf.options.map(item=>item.id)).toEqual(['best','second','not-first'])
  expect(balanced.result.shelf.options.map(item=>item.id)).toEqual(['not-first','best'])
})

test('extended view merges single and extended candidates without dropping either list',()=>{
  const single=job('s','single','done',[option('single-only',{rank:[1,-10,2]})])
  const extended=job('e','extended','done',[option('extended-only',{rank:[0,-10,0]})])
  const view=designView('extended',{single,extended})
  expect(view.design.result.shelf.options.map(item=>item.id)).toEqual(['extended-only','single-only'])
})

test('duplicate IDs keep the option with stronger verified evidence',()=>{
  const weaker=option('same',{rank:[0,-10,0],matched:['a','b'],verified:['a']})
  const stronger=option('same',{rank:[2,-5,0],matched:['a','b'],verified:['a','b']})
  const view=designView('single',{
    balanced:job('b','balanced','done',[weaker]),single:job('s','single','done',[stronger]),
  })
  expect(view.design.result.shelf.options).toHaveLength(1)
  expect(view.design.result.shelf.options[0].verified).toEqual(['a','b'])
})

test('running or failed extension leaves the completed single result available',()=>{
  const single=job('s','single','done',[option('kept',{rank:[0,-10,0]})])
  for(const status of ['running','failed']){
    const view=designView('extended',{single,extended:job('e','extended',status)})
    expect(view.design.id).toBe('s')
    expect(view.design.result.shelf.options.map(item=>item.id)).toContain('kept')
  }
})

test('series candidates never enter the single-formula candidate list',()=>{
  const single=job('s','single','done',[option('single',{rank:[0,-10,0]})])
  const series=job('r','series','done',[option('series-only',{rank:[0,-10,0]})])
  const view=designView('single',{single,series})
  expect(view.design.result.shelf.options.map(item=>item.id)).toEqual(['single'])
})

test('rank comparator uses lexicographic numeric ranks and supports legacy candidates',()=>{
  const rankedBest=option('ranked',{rank:[0,-10,0],matched:['a']})
  const rankedNext=option('ranked-next',{rank:[1,-10,2],matched:['a','b']})
  expect([rankedNext,rankedBest].sort(compareDesigns).map(item=>item.id)).toEqual(['ranked','ranked-next'])

  const legacySmall={id:'legacy-small',matched:['a'],ambiguous:[],unresolved:[],rings:0,
    outside_max:0,outside_mean:0,fixed:0,variables:0}
  const legacyLarge={...legacySmall,id:'legacy-large',matched:['a','b']}
  expect([legacySmall,legacyLarge].sort(compareDesigns).map(item=>item.id)).toEqual(['legacy-large','legacy-small'])
})


test('a new comparison never inherits stale counts from an older algorithm',()=>{
  const old={...job('old','single','done',[option('stale')]),legacy:true}
  const current=job('new','balanced','done',[option('current')])
  const view=designView('single',{balanced:current,single:old})
  expect(view.design.id).toBe('new')
  expect(view.design.result.shelf.options.map(item=>item.id)).toEqual(['current'])
})

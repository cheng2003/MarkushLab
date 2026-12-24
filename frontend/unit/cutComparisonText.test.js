import assert from 'node:assert/strict'
import test from 'node:test'
import {comparisonLabels,explainCut,cutEndpoints,togglePin} from '../src/features/substituents/drawing/cutComparisonText.js'

const sites=['A','B','C','D']
const item={sites,labels:['R4','R5','R8','R9']}
const cut=parts=>({segments:parts.map((atoms,i)=>({atoms,site:sites[i]}))})
test('pin conflict preserves existing constraints and repeated clicks remove one constraint',()=>{
  const cuts=[[1,2,3],[2,3,4]].map(values=>({bonds:values.map(bond=>({bond}))}))
  const pins=[1,2,3]
  assert.equal(togglePin(cuts,pins,4),null)
  assert.deepEqual(pins,[1,2,3])
  assert.deepEqual(togglePin(cuts,pins,2),[1,3])
  assert.deepEqual(togglePin(cuts,[3],3),[])
})
test('equal segment sizes can have distinct nitrogen neighbors',()=>{
  const map={elements:['C','C','N','C','C','C','*'],lines:[[0,1],[1,2],[2,3],[2,4],[4,5],[5,6]],orders:Array(6).fill('SINGLE')}
  assert.equal(explainCut(item,cut([[5],[4],[0,1,2],[3]]),map),'氮归 R8，R9 直连氮')
  assert.equal(explainCut(item,cut([[5],[4],[1,2,3],[0]]),map),'氮归 R8，R9 经碳接氮')
})
test('read ownership and carbonyl bond order from the actual drawing',()=>{
  const map={elements:['C','C','O','N','C','C'],lines:[[0,1],[1,2],[1,3],[3,4],[4,5]],orders:['SINGLE','DOUBLE','SINGLE','SINGLE','SINGLE']}
  const value=cut([[5],[4],[3],[0,1,2]])
  assert.equal(explainCut(item,value,map),'羰基归 R9，氮归 R8')
  assert.equal(explainCut(item,value,{}),'')
  assert.equal(cutEndpoints({bonds:[{bond:1}]},map),'C(2)=O(3)')
})
test('a single oxygen differs from oxygen and carbon on the same site',()=>{
  const map={elements:['C','C','O','C','C'],lines:[]}
  assert.equal(explainCut(item,cut([[4],[3],[1,2],[0]]),map),'氧和一个碳归 R8')
  assert.equal(explainCut(item,cut([[4,3],[2],[1],[0]]),map),'氧单独归 R5')
})

test('identical functional-group descriptions still show the changing partition',()=>{
  const map={elements:['C','C','O','N','C','C'],lines:[[0,1],[1,2],[1,3],[3,4],[4,5]],orders:['SINGLE','DOUBLE','SINGLE','SINGLE','SINGLE']}
  const cuts=[{...cut([[5],[3,4],[1,2],[0]]),id:'a'},{...cut([[4,5],[3],[1,2],[0]]),id:'b'}]
  const words=comparisonLabels({...item,cuts},map)
  assert.notEqual(words.get('a'),words.get('b'))
  assert.match(words.get('b'),/羰基归 R8，氮归 R5.*R4 含两碳/)
})

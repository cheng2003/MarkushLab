import {expect,test} from '@playwright/test'
import {beginProvided,recognizeFormula} from './fixtures/workspace-import.js'

test('没有可定位片段时，569 条待选与未匹配编号仍可核对',async({page},info)=>{
  test.setTimeout(240000)
  const tails=['CCO','CCN','CCCl','CCBr','CCF','CCS','OCC','OCS','NCN','NCC','NCO','COC','CNC','CSC','OCO']
  const sides=['Cl','Br','C','CC','CCC','CCCC','CCCCC','C(C)C','C(C)(C)C','C#N','O','OC',
    'OCC','OCCC','N','NC','NCC','N(C)C','S','SC','C1CC1','C1CCC1','C1CCCC1','C1CCCCC1',
    'C(=O)C','C(=O)N','C(=O)O','CCCl','CCBr','CCF','CCO','CCN','CCS','COC','CNC','CSC','CCl','CBr']
  const values=sides.flatMap(side=>tails.map(tail=>'Fc1cc('+tail+')ccc1'+side)).slice(0,569)
  const records=[...values,...Array.from({length:58},(_,i)=>'C'.repeat(i+1))]
  const csv=['ID,SMILES',...records.map((raw,i)=>'S'+(i+1)+','+raw)].join('\n')
  const {head,issues}=await beginProvided(page,info,csv)
  await recognizeFormula(page,'Fc1cc([*:1][*:2])ccc1[*:3]')
  // Only the extraction index is absent. Keep the actual family candidates and failures.
  await page.route('**/drawing/fragment-choices',r=>r.fulfill({json:{
    gallery:[],fragments:[],layout:{},issues:[],unresolved:[],
  }}))
  await page.getByRole('button',{name:'预览匹配结果',exact:true}).click()
  const hub=page.getByRole('region',{name:'匹配总览'})
  await expect(hub).toContainText('待选拆法 569 个',{timeout:155000})
  await expect(hub).toContainText('未匹配 58 个')
  await expect(hub.getByRole('button',{name:'按片段批量处理'})).toHaveCount(0)
  await hub.locator('..').getByRole('button',{name:'全部工具'}).click()
  const fallback=page.getByRole('button',{name:/逐类比较整套取值 · 569 条/})
  await expect(fallback).toBeVisible({timeout:155000})
  await expect(page.locator('.drawing-totals')).toContainText('待选拆分方式 569 条')
  await expect(page.locator('.drawing-totals')).toContainText('暂未匹配 58 条')
  await expect(page.locator('.fc-panel')).not.toContainText('全部完成')
  await fallback.click()
  await page.getByLabel('按编号查找要核对的类').fill('S569')
  await expect(page.locator('.drawing-browser .drawing-family summary')).toContainText('S569')
  await page.getByRole('button',{name:'暂未匹配 58 条'}).click()
  const lookup=page.getByLabel('定位异常编号')
  await lookup.fill('S627')
  await expect(page.locator('.network-grid b')).toHaveText(['S627'])
  await page.screenshot({path:info.outputPath('no-fragment.png')})
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

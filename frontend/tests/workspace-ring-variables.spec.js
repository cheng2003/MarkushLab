import {test,expect} from '@playwright/test'
import {beginProvided} from './fixtures/workspace-import.js'
import {downloadWord} from './fixtures/project.js'

const button=(scope,name)=>scope.getByRole('button',{name,exact:true})
test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1')
test.use({viewport:{width:1366,height:768},actionTimeout:15000})
const csv='id,smiles\nA,Fc1c(Cl)cc(Br)cc1\nB,Fc1c(Cl)nc(Br)cc1\nC,Fc1c(Cl)nc(Br)nc1'

async function begin(page,info){
  const state=await beginProvided(page,info,csv)
  await page.keyboard.press('Escape')
  await button(page,'绘制通式').click()
  const editor=page.getByRole('dialog',{name:'新画通式'})
  const canvas=editor.getByTestId('canvas')
  await expect(button(editor,'按此通式预览拆分')).toBeEnabled({timeout:45000})
  await button(editor,'通过 SMILES 载入结构').click()
  await editor.getByLabel('结构 SMILES',{exact:true}).fill('FC1=C(Cl)C=C(Br)[*:7]=C1')
  await button(editor,'载入画布').click()
  await expect(canvas.getByText('R7',{exact:true}).first()).toBeVisible()
  await button(editor,'变量设置').click()
  await editor.getByRole('button',{name:/^框选/}).click()
  // Identify each unsubstituted C by geometry, independently of the writer's traversal.
  async function choose(between){
    const point=await canvas.getByTestId('atom').evaluateAll((atoms,between)=>{
      const pts=atoms.map(e=>{
        const b=e.getBoundingClientRect()
        return {label:e.getAttribute('data-atomLabel'),x:b.x+b.width/2,y:b.y+b.height/2}
      })
      const to=(p,t)=>Math.hypot(p.x-t.x,p.y-t.y)
      const ends=pts.filter(p=>between.includes(p.label))
      if(ends.length!==2)return null
      const distance=p=>to(p,ends[0])+to(p,ends[1])
      const free=pts.filter(p=>p.label==='C'&&pts.filter(t=>t!==p&&to(p,t)<55).length===2)
      const c=free.sort((a,b)=>distance(a)-distance(b))[0]
      return c&&[c.x,c.y]
    },between)
    expect(point).toBeTruthy()
    await page.mouse.click(...point)
  }
  return {...state,editor,canvas,choose}
}

async function preview(page,info,state,labels){
  const {editor,head,issues}=state
  await page.screenshot({path:info.outputPath('canvas.png')})
  const response=page.waitForResponse(r=>r.url().endsWith('/structure/molfile-to-smiles'))
  await button(editor,'按此通式预览拆分').click()
  expect((await response).status()).toBe(200)
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 3 条',{timeout:35000})
  const box=page.locator('.network-check')
  await box.locator('summary').click()
  for(const label of labels)await expect(box).toContainText(label)
  await page.screenshot({path:info.outputPath('preview.png')})
  expect(await head()).toBeNull()
  if(!await button(page,'创建基础稿').isVisible())await button(page,'检查保存影响').click()
  await button(page,'创建基础稿').click()
  const table=page.getByRole('table',{name:'取代基结构矩阵'})
  await expect(table).toBeVisible({timeout:30000})
  for(const label of labels)await expect(table.locator('thead')).toContainText(label)
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/正文与导出/}).click()
  await expect(page.locator('.wd-coverage')).toContainText('3 / 3',{timeout:35000})
  const word=await downloadWord(page,page.getByRole('link',{name:'导出待核对稿 Word'}))
  await word.saveAs(info.outputPath('ring.docx'))
  expect(issues).toEqual([])
}

for(const label of ['R27','X2']){
  test('环内自定义变量 '+label+' 保留连接关系',async({page},info)=>{
    const state=await begin(page,info)
    const {editor,choose}=state
    await choose(['Cl','Br'])
    await editor.getByLabel('自定义变量名',{exact:true}).fill(label)
    await button(editor,'应用到选中原子').click()
    if(label==='X2')await expect(editor).toContainText('X2 目前是片段名称')
    await preview(page,info,state,['R7',label])
  })
}

test('实际设置两个环内 X 位，同时保留独立的 R7',async({page},info)=>{
  const state=await begin(page,info)
  const {editor,choose}=state
  await choose(['F','R#'])
  await button(editor,'设为 X1').click()
  await choose(['Cl','Br'])
  await button(editor,'设为 X2').click()
  await expect(editor).toContainText('X2=CH/N')
  await preview(page,info,state,['X1','X2','R7'])
})

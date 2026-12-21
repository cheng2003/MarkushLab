import {test,expect} from '@playwright/test'
import {beginProvided} from './fixtures/workspace-import.js'
import {downloadWord} from './fixtures/project.js'

const button=(at,name)=>at.getByRole('button',{name,exact:true})

test('通式不指定手性时同一组取代基可保留相反构型',async({page},info)=>{
  test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1')
  const csv='ID,SMILES\nA,C[C@H](Br)C#N\nB,C[C@@H](Br)C#N'
  const {issues}=await beginProvided(page,info,csv)
  await page.keyboard.press('Escape')
  await button(page,'绘制通式').click()
  const editor=page.getByRole('dialog',{name:'新画通式'})
  await expect(button(editor,'按此通式预览拆分')).toBeEnabled({timeout:45000})
  await button(editor,'通过 SMILES 载入结构').click()
  await editor.getByLabel('结构 SMILES',{exact:true}).fill('CC([*:12])C#N')
  await button(editor,'载入画布').click()
  await expect(editor.getByTestId('canvas').getByText('R12',{exact:true}).first()).toBeVisible()
  await button(editor,'按此通式预览拆分').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 2 条')
  await expect(page.getByText(/通式未限定的手性已按原分子保留，共 2 条/).first()).toBeVisible()
  if(!await button(page,'创建基础稿').isVisible())await button(page,'检查保存影响').click()
  await button(page,'创建基础稿').click()
  const table=page.getByRole('table',{name:'取代基结构矩阵'})
  await expect(table).toBeVisible()
  const centers=page.getByText(/原始手性 · 原子 2/)
  await expect(centers).toBeVisible()
  const first=await centers.innerText()
  await table.locator('tbody tr').nth(1).getByText('B',{exact:true}).click()
  await expect(centers).toContainText(first.includes('(R)')?'(S)':'(R)')
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/正文与导出/}).click()
  await expect(page.locator('.wd-coverage')).toContainText('2 / 2')
  await button(page,'导出设置').click()
  const audit=await downloadWord(page,button(page,'导出正文核对表'))
  await audit.saveAs(info.outputPath('chirality-audit.docx'))
  expect(issues).toEqual([])
})

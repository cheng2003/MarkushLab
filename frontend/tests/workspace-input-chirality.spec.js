import {openSavedDraft} from './fixtures/saved-draft.js'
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
  await expect(button(editor,'预览匹配结果')).toBeEnabled({timeout:45000})
  await button(editor,'通过 SMILES 载入结构').click()
  await editor.getByLabel('结构 SMILES',{exact:true}).fill('CC([*:12])C#N')
  await button(editor,'载入画布').click()
  await expect(editor.getByTestId('canvas').getByText('R12',{exact:true}).first()).toBeVisible()
  await button(editor,'预览匹配结果').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 2 条')
  await expect(page.getByText(/通式未限定的手性已按原分子保留，共 2 条/).first()).toBeVisible()
  if(!await button(page,'批量提取取代基并建稿').isVisible())await button(page,'检查保存影响').click()
  await button(page,'批量提取取代基并建稿').click()
  const table=page.getByRole('table',{name:'取代基结构矩阵'})
  await expect(table).toBeVisible()
  const centers=page.getByText(/原始手性 · 原子 2/)
  await expect(centers).toBeVisible()
  const first=await centers.innerText()
  await table.locator('tbody tr').nth(1).getByText('B',{exact:true}).click()
  await expect(centers).toContainText(first.includes('(R)')?'(S)':'(R)')
  await page.reload()
  await openSavedDraft(page)
  await expect(page.locator('.wd-coverage')).toContainText('2 / 2')
  await button(page,'导出设置').click()
  await page.getByLabel('核对结果及结构对应表',{exact:true}).check()
  await page.getByLabel('通式结构图',{exact:true}).uncheck()
  await page.getByLabel('完整通式定义',{exact:true}).uncheck()
  const audit=await downloadWord(page,page.getByRole('link',{name:'导出正文核对表 Word',exact:true}))
  expect(audit.suggestedFilename()).toContain('核对表-')
  await audit.saveAs(info.outputPath('chirality-audit.docx'))
  expect(issues).toEqual([])
})

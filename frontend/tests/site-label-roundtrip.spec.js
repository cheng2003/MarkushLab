import {openProject,importDraft,openSystemPaper,expandSystemPaper} from './fixtures/project.js'
import { test, expect } from '@playwright/test'

test('环变量和普通 R 位反复改名后不交换分配结果', async ({page}, testInfo) => {
  const project=await openProject(page,'环名专项')
  const root='/api/projects/'+project
  const click = (root,name)=>root.getByRole('button',{name,exact:true}).last().click()
  await importDraft(page,{name:'aliases.csv',mimeType:'text/csv',
    buffer: Buffer.from('id,SMILES\nM1,Cc1ncc(OC)cc1\nM2,CCc1ncc(OC)cc1\nM3,Cc1ncc(OCCC)cc1\n')})
  const draft = page.getByRole('region',{name:'基础权利要求草稿'})
  const editor = page.getByRole('dialog',{name:/编辑结构/})
  const canvas = editor.getByTestId('canvas')
  async function readGroups(){
    const {project}=await (await page.request.get(root)).json()
    const {job,revision}=await (await page.request.get(root+'/revisions/'+project.head_id)).json()
    expect(job.result.verified_ids.slice().sort()).toEqual(['M1','M2','M3'])
    return revision.data.groups.map(g=>g.assignments)
  }
  const line = name => draft.locator('.draft-line').filter({hasText:name+'选自'})
  await expandSystemPaper(page)
  const groups=await readGroups()
  const original = await Promise.all(['R1','R2'].map(name=>line(name).innerText()))
  expect(original[0].split('选自')[1]).not.toBe(original[1].split('选自')[1])
  for (const [from,to,expected] of [['R1','环A',['环A','R2']],['R2','环B',['环A','环B']],['环A','R1',['R1','环B']]]) {
    await click(draft,'编辑结构 式（I-1）')
    const input = editor.getByRole('textbox',{name:'自定义变量名',exact:true})
    // On the last round deliberately pick the other site after the warning.
    const retarget=from==='环A'
    await canvas.getByText(retarget?'环B':from,{exact:true}).first().click()
    if(from==='R2'||retarget){
      await input.fill('环A')
      await click(editor,'应用到选中原子')
      await expect(editor.getByRole('alert')).toContainText('已存在变量 环A')
      await canvas.screenshot({path:testInfo.outputPath('conflict-'+from+'.png')})
      if(retarget)await canvas.getByText(from,{exact:true}).first().click()
    }
    await input.fill(to)
    await click(editor,'应用到选中原子')
    await expect(canvas.getByText(to,{exact:true})).toBeVisible()
    await canvas.screenshot({path:testInfo.outputPath(to+'.png')})
    await click(editor,'保存并重新核算')
    await expect(editor).toHaveCount(0)
    await page.reload()
    await openSystemPaper(page)
    expect(await readGroups()).toEqual(groups)
    for (const [index,name] of expected.entries()) {
      await expect(line(name)).toHaveText(original[index].replace('R'+(index+1), name))
    }
    await draft.screenshot({path:testInfo.outputPath('draft-'+to+'.png')})
  }
})

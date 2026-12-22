import {expect,test} from '@playwright/test'
import {openDraftAction,openProject,downloadWord,waitJob} from './fixtures/project.js'

test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1','Isolated workspace only')
const button=(scope,name)=>scope.getByRole('button',{name,exact:true})
const headers={'X-Markush-Request':'1'}

async function series(page,title,rows) {
  const project=await openProject(page,title)
  const root='/api/projects/'+project
  const uploaded=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  await page.getByLabel('导入清单').setInputFiles({name:'series.csv',mimeType:'text/csv',
    buffer:Buffer.from(['id,SMILES',...rows,''].join('\n'))})
  const {batch_id}=await (await uploaded).json()
  const state=async()=>(await (await page.request.get(root)).json())
  return {root,batch_id,state}
}

test('高级设置指定骨架，取消不写稿，手动保存首稿只建一版',async({page})=>{
  const {state}=await series(page,'合成指定骨架',['M1,CCF','M2,CCCl'])
  await page.getByText('高级设置',{exact:true}).click()
  await button(page,'指定骨架拆分').click()
  await page.getByLabel('指定骨架 SMILES',{exact:true}).fill('CC[*:1]')
  await button(page,'重新拆分').click()
  await expect(page.getByText(/D1 · 指定骨架/)).toBeVisible()
  const open=button(page,'手动生成草稿')
  await open.click()
  const draft=page.getByRole('dialog',{name:'核对基础稿'})
  await expect(draft.getByLabel('分子 M1 的取代基')).toHaveValue(/F/)
  await expect(draft.getByLabel('分子 M2 的取代基')).toHaveValue(/Cl/)
  await button(draft,'取消').click()
  expect((await state()).project.head_id).toBeNull()
  await open.click()
  await button(draft,'保存基础稿并核算').click()
  await expect(draft).toBeHidden()
  await expect.poll(async()=>(await state()).versions.length).toBe(1)
  await openDraftAction(page,'当前稿的其他方案')
  const original=page.getByRole('button',{name:/^查看结构原图 /}).first()
  await original.click()
  const picture=page.getByRole('dialog',{name:/单一通式.*原图/})
  await expect(picture.getByRole('img')).toBeVisible()
  await button(picture,'关闭').click()
  await expect(picture).toBeHidden()
  expect((await state()).versions).toHaveLength(1)
  expect(await page.pageErrors()).toEqual([])
})

test('双端桥接的单一候选与已存分组各自导出，切换回原稿不重复建版',async({page},info)=>{
  const {root,batch_id,state}=await series(page,'合成桥接方案',[
    'A,Fc1ccc(Cc2ccccn2)cc1','B,Fc1ccc(CCc2ccccn2)cc1','C,Fc1ccc(COCc2ccccn2)cc1',
  ])
  const core='Fc1ccc([*:1])cc1.c1ccc([*:2])nc1'
  const save=await page.request.post(root+'/revisions',{headers,data:{batch_id,stage:1,title:'桥接草稿',
    groups:[{name:'一类桥接结构',core,assignments:{A:['C([*:1])[*:2]'],B:['C(C[*:2])[*:1]']}},
      {name:'二类桥接结构',core,assignments:{C:['C(OC[*:2])[*:1]']}}]}})
  expect(save.ok()).toBeTruthy()
  const {revision_id,job_id}=await save.json()
  await waitJob(page,root,job_id)
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/通式设计/}).click()
  await openDraftAction(page,'当前稿的其他方案')
  const unique=page.getByRole('article',{name:'单一通式'})
  await button(unique,'尝试生成单一通式').click()
  const preview=async(name,endpoint,filename)=>{
    const card=page.getByRole('article',{name,exact:true})
    const open=card.getByRole('button',{name:/^查看结构原图 /}).first()
    await open.click({timeout:25000})
    const picture=page.getByRole('dialog',{name:new RegExp(name+'.*原图')})
    await expect(picture.getByRole('img')).toBeVisible()
    await button(picture,'关闭').click()
    await expect(picture).toBeHidden()
    await button(card,'预览'+name+'草稿').click({timeout:25000})
    const dialog=page.getByRole('dialog',{name:name+'预览'})
    const link=dialog.getByRole('link',{name:'导出待核对稿 Word'})
    await expect(link).toHaveAttribute('href',new RegExp(endpoint))
    const doc=await downloadWord(page,link)
    await doc.saveAs(info.outputPath(filename+'.docx'))
    return button(dialog,'采用为当前草稿')
  }
  const path=root+'/revisions/'+revision_id
  const adopt=await preview('单一通式',path+'/total-formula/word','candidate')
  expect((await state()).versions).toHaveLength(1)
  await adopt.click()
  await expect.poll(async()=>(await state()).versions.length).toBe(2)
  const current=(await state()).project.head_id
  expect(current).not.toBe(revision_id)
  await openDraftAction(page,'当前稿的其他方案')
  const back=await preview('分组通式',path+'/word','grouped')
  expect((await state()).project.head_id).toBe(current)
  await back.click()
  await expect.poll(async()=>(await state()).project.head_id).toBe(revision_id)
  await button(page,'版本记录').click()
  const history=page.getByRole('region',{name:'版本记录'})
  const saved=history.getByRole('button',{name:/第 2 版/})
  await expect(saved).toHaveAttribute('data-version',current)
  await saved.click()
  await expect(page.getByText('历史稿 · 只读',{exact:true})).toBeVisible()
  await button(page,'放大当前结构').click()
  const original=page.getByRole('dialog',{name:/原图/})
  await expect(original.getByRole('img')).toBeVisible()
  await button(original,'关闭').click()
  await expect(button(page,'采用为当前草稿')).toHaveCount(0)
  await button(page,'返回当前稿').click()
  expect((await state()).project.head_id).toBe(revision_id)
  expect((await state()).versions).toHaveLength(2)
  expect(await page.pageErrors()).toEqual([])
})

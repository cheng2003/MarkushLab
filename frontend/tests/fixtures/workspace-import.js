import {expect} from '@playwright/test'
import {createProject,login} from './project.js'

export const compounds={
  complete:['COc1ccc(F)cc1','CCOc1ccc(F)cc1','CCCOc1ccc(F)cc1','CC(C)Oc1ccc(F)cc1',
    'C1CC1Oc1ccc(F)cc1','NCCOc1ccc(F)cc1','OCCOc1ccc(F)cc1','FC1=CC=C(OCc2ccccc2)C=C1'],
  ring:['COc1cc(F)ccc1','CCOc1cc(F)ccc1','CCCOc1cc(F)ccc1','CC(C)Oc1cc(F)ccc1',
    'C1CC1Oc1cc(F)ccc1','COc1nc(F)ccc1','CCOc1nc(F)ccc1','CCCOc1nc(F)ccc1'],
  twoVariable:['COc1ccc(NC)cc1','CCOc1ccc(NCC)cc1','CCCOc1ccc(NCCC)cc1','COc1ccc(NCC)cc1',
    'CCOc1ccc(NC)cc1','COc1ccc(NCc2ccccc2)cc1','CCOc1ccc(NC2CC2)cc1','CCCOc1ccc(NCCO)cc1'],
  mixed:[...['C','CC','CCC','CCCC','CCCCC','CCCCCC'].map(side=>side+'Oc1cc(F)ccc1'),
    'Fc1cccc(OCCC(C)(C)COc2cccc(F)c2)c1','COc1nc(F)ccc1'],
  long:Array.from({length:146},(_,i)=>'C'.repeat(1+Math.floor(i/13))+'C(=O)N'+'C'.repeat(1+i%13)+'Oc1ccc(F)cc1'),
}

export const formulas={single:'[*:1]Oc1ccc(F)cc1',ring:'[*:1]Oc1cc(F)ccc1',twoVariable:'[*:1]Oc1ccc(N[*:2])cc1'}

export function csvFile(rows,name='workspace-input.csv'){
  const csv=['ID,SMILES',...rows.map((value,i)=>String(i+1).padStart(3,'0')+','+value)].join('\n')+'\n'
  return {name,mimeType:'text/csv',buffer:Buffer.from(csv)}
}

async function upload(page,info,file,capture=false){
  const issues=[]
  page.on('pageerror',e=>issues.push(e.message))
  page.on('request',request=>{
    if(/^https?:/.test(request.url())&&new URL(request.url()).hostname!=='127.0.0.1')issues.push('Non-local request')
  })
  await login(page)
  const title=info.repeatEachIndex?info.title+' · '+(info.repeatEachIndex+1):info.title
  const project=await createProject(page,title)
  // The previous project can also have an empty import panel.
  await expect(page.getByRole('heading',{name:title,exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'选择文件',exact:true})).toBeEnabled()
  if(capture)await page.screenshot({path:info.outputPath('import.png')})
  const root='/api/projects/'+project
  const receipt=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  await page.getByLabel('导入清单').setInputFiles(file)
  const response=await receipt
  expect(response.ok()).toBeTruthy()
  expect(new URL(response.url()).pathname).toBe(root+'/imports')
  const head=async()=>(await (await page.request.get(root)).json()).project.head_id
  expect((await response.json()).job_id).toBeNull()
  await expect(page.getByRole('button',{name:'我已有通式',exact:true})).toHaveAttribute('aria-pressed','true')
  expect((await (await page.request.get(root)).json()).jobs).toEqual([])
  if(capture){
    await page.locator('.v2-zoom img').evaluate(img=>img.decode())
    await page.screenshot({path:info.outputPath('design.png')})
  }
  return {issues,root,head}
}

export function importBatch(page,info,rows=compounds.complete){
  return upload(page,info,csvFile(rows),true)
}

export async function beginProvided(page,info,csv){
  const file=csv?{name:'series.csv',mimeType:'text/csv',buffer:Buffer.from(csv)}:csvFile(compounds.complete)
  const result=await upload(page,info,file)
  await page.getByRole('button',{name:'导入或粘贴通式',exact:true}).click()
  return result
}

export async function recognizeFormula(page,formula){
  const text=page.getByLabel('粘贴通式文本',{exact:true})
  // Reopening can retain the preview. Filling the same value does not fire onChange.
  if(await text.inputValue()===formula)await text.clear()
  await text.fill(formula)
  await page.getByRole('button',{name:'识别并预览',exact:true}).click()
}

import {test,expect} from '@playwright/test'


const live=process.env.MARKUSH_SYNTHETIC_ADVICE==='1'&&process.env.MARKUSH_WORKSPACE_AGENT==='1'&&
  !process.env.MARKUSH_BROWSER_DATA&&process.env.MARKUSH_LOCAL_ONLY==='0'
test.skip(process.env.MARKUSH_LOCAL_ONLY!=='1'&&!live,'Isolated workspace only')
test.use({viewport:{width:1440,height:900}})
const button=(page,name)=>page.getByRole('button',{name,exact:true})
const input=(page,name)=>page.getByLabel(name,{exact:true})
const matrix=page=>page.getByRole('table',{name:'取代基结构矩阵'})

async function begin(page,info,csv) {
  const issues=[]
  page.on('pageerror',e=>issues.push(e.message))
  page.on('request',request=>{
    if(/^https?:/.test(request.url())&&new URL(request.url()).hostname!=='127.0.0.1')issues.push('Non-local request')
  })
  await page.goto('/')
  await input(page,'账号').fill('browser-test')
  await input(page,'密码').fill(process.env.MARKUSH_BROWSER_PASSWORD)
  await button(page,'登录').click()
  await button(page,'新建项目').click()
  await page.getByPlaceholder('输入项目名称').fill(info.title)
  await button(page,'创建项目').click()
  await expect(page.getByText('导入后保存在当前项目。',{exact:false})).toBeVisible()
  const receipt=page.waitForResponse(r=>r.url().endsWith('/imports?start=validate_only'))
  if(csv) await input(page,'导入清单').setInputFiles({name:'series.csv',mimeType:'text/csv',buffer:Buffer.from(csv)})
  else await button(page,'载入 8 条合成示例').click()
  const root=new URL((await receipt).url()).pathname.split('/imports')[0]
  const head=async()=>(await (await page.request.get(root)).json()).project.head_id
  await button(page,'导入或粘贴通式').click()
  return {issues,head}
}

async function match(page) {
  await button(page,'确认通式并匹配整批').click()
  const save=button(page,'确认保存拆分结果')
  const check=button(page,'保存前检查改动')
  await expect(save.or(check).first()).toBeVisible()
  if(await save.isVisible())await save.click()
  else {
    await check.click()
    await button(page,'确认保存新版本').click()
  }
  await expect(matrix(page)).toBeVisible()
}

test('多种归属保留到矩阵，取消预览，逐条锁定后重载',async({page},info)=>{
  const {issues,head}=await begin(page,info,'ID,SMILES\n01,Cc1ccc(C)cc1\n02,CCc1ccc(CC)cc1\n03,Cc1ccc(F)cc1\n04,Cc1ccc(F)cc1\n05,CCC\n06,bad\n')
  await input(page,'粘贴通式文本').fill('[*:1]c1ccc([*:2])cc1')
  await button(page,'识别并预览').click()
  await match(page)
  const old=await head()
  await button(page,'多种归属待确认 2').click()
  await expect(matrix(page).locator('tbody tr')).toHaveCount(2)
  await page.screenshot({path:info.outputPath('matrix.png')})
  const open=async()=>{
    await button(page,'比较取代基归属 · 2 种').click()
    await input(page,'方案 1').check()
    await expect(page.getByRole('dialog').locator('.ws-option')).toHaveCount(2)
    await expect(input(page,'同时处理 04')).not.toBeChecked()
  }
  await open()
  await input(page,'同时处理 04').check()
  await button(page,'预览归属影响').click()
  await expect(page.locator('.ws-impact')).toContainText('03、04')
  await page.getByRole('dialog').screenshot({path:info.outputPath('choices.png')})
  await page.getByRole('dialog').getByRole('button',{name:'取消',exact:true}).click()
  expect(await head()).toBe(old)
  await open()
  await input(page,'锁定本次确认的归属').check()
  await button(page,'预览归属影响').click()
  await button(page,'确认归属并保存新版本').click()
  await expect(button(page,'多种归属待确认 1')).toBeVisible()
  expect(await head()).not.toBe(old)
  await page.reload()
  await page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/取代基核对/}).click()
  await expect(input(page,'匹配状态')).toHaveValue('ambiguous')
  await expect(matrix(page).locator('tbody tr')).toHaveCount(1)
  await expect(matrix(page).locator('tbody tr')).toContainText('04')
  await button(page,'清空筛选').click()
  await button(page,'核对 03 R1 手绘通式 1').click()
  await expect(button(page,'解除锁定')).toBeVisible()
  await button(page,'多种归属待确认 1').click()
  await expect(matrix(page).locator('tbody tr')).toContainText('04')
  expect(issues).toEqual([])
})


test('已有通式能按两端连接建议链长并保留零个亚甲基',async({page},info)=>{
  const {head,issues}=await begin(page,info,'ID,SMILES\nA,COc1ccc(CN)cc1\nB,CCOc1ccc(CCN)cc1\nC,COc1ccc(N)cc1\n')
  await input(page,'粘贴通式文本').fill('[*:1]Oc1ccc(CN)cc1')
  await button(page,'识别并预览').click()
  await button(page,'确认通式并匹配整批').click()
  await page.getByText('查看逐条链长').click()
  await expect(page.getByLabel('补位预览建议')).toContainText('C · n = 0（两端直接连接）')
  await page.screenshot({path:info.outputPath('length.png')})
  await button(page,'补入 C0-C2 重新预览').click()
  await expect(page.locator('.drawing-totals')).toContainText('自动匹配 3 条')
  expect(await head()).toBeNull()
  expect(issues).toEqual([])
})

test('示范哌啶环前后两键，核对羰基和同类编号',async({page},info)=>{
  const {issues}=await begin(page,info,'ID,SMILES\nP01,CC(=O)N1CCC(COc2ccc(F)cc2)CC1\nP02,CCC(=O)N1CCC(COc2ccc(F)cc2)CC1\nP03,CCOc1ccc(F)cc1\n')
  await input(page,'粘贴通式文本').fill('[*:1]Oc1ccc(F)cc1')
  await button(page,'识别并预览').click()
  await match(page)
  const loaded=page.waitForResponse(r=>r.url().endsWith('/workspace/cuts'))
  await button(page,'点键拆分为相连变量').click()
  const choices=(await (await loaded).json()).choices
  const before=choices.findIndex(c=>!c.left.rings&&c.right.rings)
  const after=choices.findIndex(c=>c.left.rings&&c.right.carbonyl)
  await page.getByLabel('归属偏好').selectOption('split')
  await expect(button(page,'选择切口 '+(before+1))).toBeDisabled()
  if(live){
    const result=page.waitForResponse(r=>r.url().endsWith('/workspace/cuts/advise'),{timeout:100000})
    await button(page,'请 Agent 比较归属').click()
    const reply=await (await result).json()
    expect(reply.warning).toBeUndefined()
    if(reply.defer){
      await expect(page.locator('.ws-advice')).toContainText('建议人工决定')
      await button(page,'选择切口 '+(after+1)).click()
    }else{
      expect(reply.action).toBe(choices[after].bond)
      await button(page,'选中建议并核对').click()
      await expect(button(page,'选择切口 '+(after+1))).toHaveAttribute('aria-pressed','true')
    }
    await expect(button(page,'预览调整影响')).toBeEnabled()
  }else await button(page,'选择切口 '+(after+1)).click()
  await expect(page.locator('.ws-overlay g')).toHaveCount(2)
  await page.getByRole('dialog').screenshot({path:info.outputPath('ring.png')})
  await input(page,'多键连续拆分').check()
  await button(page,'选择切口 '+(before+1)).click()
  await page.getByText('同一通式下近端片段相同、切口唯一的分子').click()
  await button(page,'预览调整影响').click()
  await expect(page.locator('.ws-overlay g')).toHaveCount(3)
  await expect(page.locator('.ws-part').nth(1)).toContainText('1 个环 · 0 个羰基')
  await expect(page.locator('.ws-part').nth(2)).toContainText('0 个环 · 1 个羰基')
  await expect(page.locator('.ws-impact')).toContainText('P01、P02')
  await page.getByRole('dialog').screenshot({path:info.outputPath('chain.png')})
  await button(page,'确认切口并保存新版本').click()
  await expect(button(page,'重新调整切口')).toBeVisible()
  expect(issues).toEqual([])
})

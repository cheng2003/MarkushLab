import {expect} from '@playwright/test'
import {writeFile} from 'node:fs/promises'

export async function evidence(page,info,name,scope,items){
  const pane=scope.locator('.ws-fragment-evidence')
  await expect(pane).toHaveCount(1)
  if(!(await pane.evaluate(el=>el.open)))await pane.locator('summary').click()
  await expect(pane.locator('[data-fragment]')).toHaveCount(items.length)
  for(const item of items){
    const group=pane.locator('[data-fragment="'+item.id+'"]')
    await expect(group.locator('[data-cut]')).toHaveCount(item.plans.length)
    await expect(group.locator('img').first()).toHaveAttribute('src',new RegExp('smiles='+encodeURIComponent(item.structure).replace(/[.*+?^$()|[\]\\]/g,'\\$&')+'&'))
    for(const plan of item.plans){
      const actual=group.locator('[data-cut="'+plan.id+'"]')
      await expect(actual).toHaveAttribute('data-sources',JSON.stringify(plan.sources.map(s=>s.id)))
      for(const segment of plan.segments){
        const part=actual.locator('[data-site="'+segment.site+'"]')
        await expect(part).toContainText(segment.direction)
        expect(await part.locator('img').evaluate(img=>new URL(img.src).searchParams.get('smiles'))).toBe(segment.value)
      }
    }
  }
  await pane.evaluate(el=>el.scrollIntoView({block:'center'}))
  const capture=await pane.evaluate(async el=>{
    await Promise.all([...el.querySelectorAll('img')].map(i=>{i.loading='eager';return i.decode()}))
    return [...el.querySelectorAll('[data-fragment]')].map(f=>({
      id:f.dataset.fragment,structure:new URL(f.querySelector('img').src).searchParams.get('smiles'),
      plans:[...f.querySelectorAll('[data-cut]')].map(p=>({id:p.dataset.cut,ids:JSON.parse(p.dataset.sources),
        text:p.innerText,parts:[...p.querySelectorAll('[data-site]')].map(s=>[s.dataset.site,new URL(s.querySelector('img').src).searchParams.get('smiles')])}))
    }))
  })
  await writeFile(info.outputPath(name+'.json'),JSON.stringify(capture))
  await page.screenshot({path:info.outputPath(name+'.png'),animations:'disabled'})
  if(!await pane.evaluate(el=>!!el.closest('.wd-paper')))await pane.locator('summary').click()
}

import {expect} from '@playwright/test'

export async function openSavedDraft(page) {
  const button=name=>page.getByRole('button',{name,exact:true})
  const step=page.getByRole('navigation',{name:'工作步骤'}).getByRole('button',{name:/正文与导出/})
  await expect(step.or(button('返回基础通式')).first()).toBeVisible()
  if(await step.isVisible())await step.click()
  else{
    await button('稿件操作').click()
    await button('完整正文与导出').click()
  }
  await expect(page.locator('.wd-paper')).toBeVisible()
}

export async function openSavedDefinitions(page) {
  await page.getByRole('button',{name:'分层撰写',exact:true}).click()
  await page.getByRole('button',{name:'准备分层范围草稿',exact:true}).click()
  await expect(page.locator('.wd-scope')).toBeVisible()
}

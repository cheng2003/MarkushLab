// --repeat-each=2 runs each rehearsal at both supported review sizes.
export async function reviewViewport(page, info) {
  const narrow = info.repeatEachIndex % 2 === 0
  const viewport = narrow ? {width:1280,height:720} : {width:1440,height:960}
  await page.setViewportSize(viewport)
}

// Interactive rehearsals use the exact same fixtures and final assertions as
// unattended tests. They are opt-in and must never point at persistent data.
export async function reviewOrRun(page, info, scenario, steps, automate) {
  if (process.env.MARKUSH_UI_REVIEW !== scenario) return automate()
  if (process.env.MARKUSH_LOCAL_ONLY !== '1' || process.env.MARKUSH_BROWSER_DATA ||
      new URL(page.url()).hostname !== '127.0.0.1') {
    throw new Error('手动复核仅限本机临时合成项目。')
  }
  const limit = 5 * 60 * 1000
  info.setTimeout(info.timeout + limit)
  info.annotations.push({type:'interactive',description:scenario})
  // Keep the product DOM, keyboard focus and API requests unchanged.
  const guide = await page.context().newPage()
  try {
    await guide.setContent('<meta charset="utf-8"><title>复核步骤</title>' +
      '<main style="font:20px/1.8 system-ui;max-width:38em;margin:10vh auto">' +
      '<h1>本机合成项目复核</h1><p></p>' +
      '<p>切到工作台标签页完成操作，再回到此页点击下方文字。等待上限为 5 分钟。</p>' +
      '<details><summary style="cursor:pointer">完成操作，继续核对结果</summary></details></main>')
    await guide.locator('p').first().evaluate((el, text)=>{ el.textContent = text }, steps)
    await guide.bringToFront()
    await guide.locator('details[open]').waitFor({state:'attached',timeout:limit})
  } finally {
    await guide.close()
  }
}

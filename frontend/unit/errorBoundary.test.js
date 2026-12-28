import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import {renderToStaticMarkup} from 'react-dom/server'
import {createServer} from 'vite'

test('错误提示明确告知未保存内容风险，重试由用户主动触发', async () => {
  const vite = await createServer({configFile:false,server:{middlewareMode:true},appType:'custom'})
  try {
    const {default:Boundary} = await vite.ssrLoadModule('/src/ErrorBoundary.jsx')
    const instance = new Boundary({children:React.createElement('p',null,'工作台')})
    assert.match(renderToStaticMarkup(instance.render()),/工作台/)
    instance.state = {...instance.state,...Boundary.getDerivedStateFromError(new Error('test'))}
    const fallback = renderToStaticMarkup(instance.render())
    assert.match(fallback,/role="alert"/)
    assert.match(fallback,/未保存的修改可能丢失/)
    assert.match(fallback,/重试打开工作台/)
    instance.setState = update => {instance.state={...instance.state,...update(instance.state)}}
    instance.retry()
    assert.equal(instance.state.failed,false)
    assert.equal(instance.state.attempt,1)
  } finally {await vite.close()}
})

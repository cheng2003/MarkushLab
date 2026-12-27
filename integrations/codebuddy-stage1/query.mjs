import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { query } from '@tencent-ai/agent-sdk'

const fallbackModel = 'deepseek-v4.1-flash'
let model = fallbackModel
const key = process.env.MARKUSH_STAGE1_SDK_KEY
delete process.env.MARKUSH_STAGE1_SDK_KEY
for (const name of Object.keys(process.env)) {
  if (/^(CODEBUDDY_|WORKBUDDY_|ANTHROPIC_|OPENAI_|DEEPSEEK_)/i.test(name)) delete process.env[name]
}

const directory = mkdtempSync(join(tmpdir(), 'markush-stage1-'))
const result = { model, output: '' }
const began = Date.now()
result.bootstrap_ms = Math.round(process.uptime() * 1000)

try {
  const { prompt, systemPrompt, model: requestedModel, images, thinking } = JSON.parse(readFileSync(0, 'utf8'))
  if (requestedModel !== undefined) {
    if (typeof requestedModel !== 'string' || !/^[A-Za-z0-9._-]{1,64}$/.test(requestedModel)) {
      throw new Error('Invalid model id')
    }
    model = requestedModel
    result.model = model
  }
  if (!key || typeof prompt !== 'string') throw new Error('Configuration not available')
  async function* imagePrompt() {
    const content = [{type: 'text', text: prompt}]
    for (const image of images) {
      content.push({type: 'text', text: image.label})
      content.push({type: 'image', source: {type: 'base64', media_type: 'image/png', data: image.data}})
    }
    yield {type: 'user', session_id: '', parent_tool_use_id: null, message: {role: 'user', content}}
  }
  const models = new Set()
  let finished = false
  for await (const event of query({
    prompt: images?.length ? imagePrompt() : prompt,
    options: {
      cwd: directory,
      model,
      maxTurns: 1,
      ...(thinking === 'disabled'
        ? {thinking: {type: 'disabled'}}
        : images?.length ? {} : {effort: 'low', thinking: {type: 'enabled', budgetTokens: 2048}}),
      persistSession: false,
      settingSources: [],
      tools: [],
      strictMcpConfig: true,
      mcpServers: {},
      permissionMode: 'dontAsk',
      canUseTool: async () => ({behavior: 'deny', message: 'Read only the supplied prompt.'}),
      systemPrompt: systemPrompt || 'Return a short JSON object from the supplied SMILES.',
      env: {
        CODEBUDDY_API_KEY: key,
        CODEBUDDY_INTERNET_ENVIRONMENT: 'internal',
        CODEBUDDY_CONFIG_DIR: directory,
        CODEBUDDY_MAX_RETRIES: '0',
        CODEBUDDY_RETRY_WATCHDOG: '0',
        DISABLE_TELEMETRY: '1',
      },
    },
  })) {
    if (result.first_event_ms == null) result.first_event_ms = Date.now() - began
    if (event.type === 'assistant' && result.assistant_ms == null) result.assistant_ms = Date.now() - began
    if (event.type === 'assistant' && event.message?.model) models.add(event.message.model)
    if (event.type === 'error') throw new Error('Failed model response')
    if (event.type !== 'result') continue
    if (finished || event.is_error || event.subtype !== 'success' || event.errors?.length ||
        models.size !== 1 || !models.has(model)) {
      throw new Error('The requested model did not finish successfully')
    }
    finished = true
    result.output = event.result
    if (event.usage) {
      result.usage = Object.fromEntries(Object.entries(event.usage).filter(([,value]) => Number.isFinite(value)))
    }
  }
  if (!finished || models.size !== 1 || !models.has(model) ||
      typeof result.output !== 'string' || !result.output.trim()) throw new Error('No model response')
  result.seconds = (Date.now() - began) / 1000
  process.stdout.write(JSON.stringify(result))
} catch {
  // CLI errors can contain request data. Return only a fixed message to the app.
  process.stdout.write(JSON.stringify({error: 'WorkBuddy 未能返回完整的骨架结果。'}))
  process.exitCode = 1
} finally {
  try { rmSync(directory, {recursive: true, force: true, maxRetries: 2}) } catch { /* the request result is independent of cleanup */ }
}

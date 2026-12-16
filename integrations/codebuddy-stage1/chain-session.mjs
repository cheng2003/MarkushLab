// Dedicated to one user request. No conversation, credential or tool is shared across snapshots.
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { unstable_v2_createSession as createSession } from '@tencent-ai/agent-sdk'

const model = process.env.MARKUSH_STAGE1_SDK_MODEL
const key = process.env.MARKUSH_STAGE1_SDK_KEY
delete process.env.MARKUSH_STAGE1_SDK_MODEL
delete process.env.MARKUSH_STAGE1_SDK_KEY
for (const name of Object.keys(process.env)) {
  if (/^(CODEBUDDY_|WORKBUDDY_|ANTHROPIC_|OPENAI_|DEEPSEEK_)/i.test(name)) delete process.env[name]
}

const directory = mkdtempSync(join(tmpdir(),'markush-cuts-'))
const input = createInterface({input:process.stdin, crlfDelay:Infinity})
// Attach the iterator before any await. A small local trial can finish before
// SDK startup, and readline would otherwise drop the first complete line.
const requests = input[Symbol.asyncIterator]()
const began = Date.now()
const bootstrap = Math.round(process.uptime()*1000)
let session
let timer
function cleanup() {
  clearTimeout(timer)
  try { session?.close() } catch {}
  input.close()
  try { rmSync(directory,{recursive:true,force:true,maxRetries:2}) } catch {}
}
function limit(ms) {
  clearTimeout(timer)
  timer = setTimeout(()=>{
    process.exitCode=1
    cleanup()
    process.stdin.destroy()
  },ms)
  timer.unref()
}
try {
  if (!key || !/^[A-Za-z0-9._-]{1,64}$/.test(model || '')) throw new Error()
  limit(75000)
  session = createSession({
    cwd:directory, model, maxTurns:3, thinking:{type:'disabled'},
    tools:[], strictMcpConfig:true, mcpServers:{}, settingSources:[], persistSession:false,
    permissionMode:'dontAsk', canUseTool:async()=>({behavior:'deny',message:'No external tools allowed.'}),
    systemPrompt:'Return a short JSON response to the current chemistry question. Do not call SDK tools.',
    env:{
      CODEBUDDY_API_KEY:key, CODEBUDDY_INTERNET_ENVIRONMENT:'internal',
      CODEBUDDY_CONFIG_DIR:directory, CODEBUDDY_MAX_RETRIES:'0',
      CODEBUDDY_RETRY_WATCHDOG:'0', DISABLE_TELEMETRY:'1',
    },
  })
  await session.connect()
  const connected = Date.now()
  // connect() only spawns the CLI. Start its read-only handshake while local
  // checks run. This control call has no model prompt and changes no settings.
  let ready
  const initialize = session.getAvailableModes?.().then(()=>{ready=Date.now()}).catch(()=>{})
  let waiting = connected
  let turn = 0
  for await (const line of requests) {
    const {prompt, timeout_ms:timeout} = JSON.parse(line)
    if (++turn>3 || typeof prompt!=='string' || prompt.length>50000 || !Number.isInteger(timeout) || timeout<1) throw new Error()
    const started=Date.now()
    limit(Math.min(timeout,30000))
    const meta = {turn,model,wait_input_ms:started-waiting}
    if (turn===1) Object.assign(meta,{bootstrap_ms:bootstrap,connect_ms:connected-began})
    const models = new Set()
    if (turn===1) {
      await initialize
      if (ready) meta.initialize_ms=ready-connected
    }
    const sending = Date.now()
    await session.send(prompt)
    meta.send_ms=Date.now()-sending
    let result
    for await (const event of session.stream()) {
      meta.first_event_ms ??= Date.now()-started
      if (event.type==='assistant' && event.message?.model) {
        models.add(event.message.model)
        meta.assistant_ms ??= Date.now()-started
      }
      if (event.type==='result' && !event.is_error && event.subtype==='success') result=event.result
    }
    if (models.size!==1 || !models.has(model) || typeof result!=='string' || !result.trim() || result.length>4096) throw new Error()
    meta.seconds=(Date.now()-started)/1000
    process.stdout.write(JSON.stringify({...meta,output:result})+'\n')
    waiting = Date.now()
    limit(75000)
  }
} catch {
  process.stdout.write('{"error":"failed"}\n')
  process.exitCode=1
} finally {
  cleanup()
}

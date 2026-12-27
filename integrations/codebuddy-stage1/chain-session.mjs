// An idle runner has only fixed settings and an empty, private SDK directory.
// Once claimed, the runner serves exactly one task, then exits. No resume.
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { query, unstable_v2_createSession as createSession } from '@tencent-ai/agent-sdk'

const model = process.env.MARKUSH_STAGE1_SDK_MODEL
const key = process.env.MARKUSH_STAGE1_SDK_KEY
const profile = process.env.MARKUSH_STAGE1_SDK_PROFILE
const chain = !profile || profile === 'chain' // support already-running older Python hosts
for (const name of Object.keys(process.env)) {
  if (/^(MARKUSH_STAGE1_|CODEBUDDY_|WORKBUDDY_|ANTHROPIC_|OPENAI_|DEEPSEEK_)/i.test(name)) delete process.env[name]
}

const directory = mkdtempSync(join(tmpdir(), 'markush-private-'))
const input = createInterface({input:process.stdin, crlfDelay:Infinity})
const requests = input[Symbol.asyncIterator]()
const began = Date.now()
const bootstrap = Math.round(process.uptime()*1000)
const write = data => process.stdout.write(JSON.stringify(data)+'\n')
const stage = name => { if (profile) write({stage:name}) }
let session, timer, current
function limit(ms) {
  clearTimeout(timer)
  timer = setTimeout(() => {
    session?.close?.()
    process.exit(1)
  }, ms)
  timer.unref()
}
// The parent also enforces the deadline and owns the entire process tree.
input.on('close', () => {
  if (current) {
    void session?.interrupt?.().catch(()=>{})
    limit(500)
  } else if (session) {
    session.close?.()
    limit(500)
  }
})

async function* singleMessage() {
  const {prompt, images} = current
  const content = [{type:'text', text:prompt}]
  for (const image of images || []) {
    content.push({type:'text', text:image.label})
    content.push({type:'image', source:{type:'base64', media_type:'image/png', data:image.data}})
  }
  yield {type:'user', session_id:'', parent_tool_use_id:null, message:{role:'user',content}}
}

try {
  if (!key || !/^[A-Za-z0-9._-]{1,64}$/.test(model || '')) throw new Error()
  if (!chain && !['standard','layout','image'].includes(profile)) throw new Error()
  limit(120000)
  const options = {
    cwd:directory, model, maxTurns:chain ? 3 : 1,
    ...(chain || profile==='image' ? {thinking:{type:'disabled'}}
      : {effort:'low', thinking:{type:'enabled',budgetTokens:2048}}),
    includePartialMessages:true,
    tools:[], strictMcpConfig:true, mcpServers:{}, settingSources:[], persistSession:false,
    permissionMode:'dontAsk', canUseTool:async()=>({behavior:'deny',message:'No external tools allowed.'}),
    systemPrompt:chain ? 'Return a short JSON response to the current chemistry question. Do not call SDK tools.'
      : profile==='layout' ? 'Return a short JSON object from the supplied SMILES.'
      : 'Return one short JSON object that follows the supplied prompt. Do not call tools.',
    env:{
      CODEBUDDY_API_KEY:key, CODEBUDDY_INTERNET_ENVIRONMENT:'internal',
      CODEBUDDY_CONFIG_DIR:directory, CODEBUDDY_MAX_RETRIES:'0',
      CODEBUDDY_RETRY_WATCHDOG:'0', DISABLE_TELEMETRY:'1',
      // The isolated JSON runner uses no plugins. Avoid populating thousands
      // of marketplace files in every single-use directory.
      CODEBUDDY_SKIP_BUILTIN_MARKETPLACE:'1', DISABLE_AUTOUPDATER:'1',
    },
  }
  // query.connect() performs the handshake, but does not iterate the prompt.
  // V2 Session.connect() only spawns the CLI. A control read completes its handshake.
  session = chain ? createSession(options) : query({prompt:singleMessage(),options})
  if (chain) await session.connect()
  const connected = Date.now()
  if (chain) await session.getAvailableModes()
  else await session.connect()
  const ready = Date.now()
  stage('ready')
  let waiting = ready
  let turn = 0
  for await (const line of requests) {
    current = JSON.parse(line)
    const {prompt, timeout_ms:timeout, images} = current
    if (++turn>(chain?3:1) || typeof prompt!=='string' || (chain && prompt.length>50000)
        || Boolean(images?.length)!==(profile==='image') || !Number.isInteger(timeout) || timeout<1) throw new Error()
    const started = Date.now()
    limit(Math.min(timeout,chain?30000:300000))
    const meta = {turn,model,wait_input_ms:started-waiting}
    if (turn===1) Object.assign(meta,{bootstrap_ms:bootstrap,connect_ms:connected-began,initialize_ms:ready-connected})
    if (chain) await session.send(prompt)
    meta.send_ms=Date.now()-started
    stage('waiting')
    const models = new Set()
    // Each send owns its own result. Never publish before this iterator completes.
    let finished = false
    let result
    for await (const event of (chain ? session.stream() : session)) {
      const elapsed = Date.now()-started
      meta.first_event_ms ??= elapsed
      if (event.type==='stream_event' && event.event?.type==='content_block_delta' && meta.first_delta_ms==null) {
        meta.first_delta_ms=elapsed
        stage('analyzing')
      }
      if (event.type==='assistant' && event.message?.model) {
        models.add(event.message.model)
        meta.assistant_ms ??= elapsed
      }
      if (event.type==='error') throw new Error()
      if (event.type==='result') {
        if (finished || event.is_error || event.subtype!=='success' || event.errors?.length ||
            models.size!==1 || !models.has(model)) throw new Error()
        finished = true
        result=event.result
        if (Number.isFinite(event.duration_api_ms)) meta.api_ms=event.duration_api_ms
        if (event.usage) meta.usage=Object.fromEntries(Object.entries(event.usage).filter(([,v])=>Number.isFinite(v)))
      }
    }
    if (models.size!==1 || !models.has(model) || typeof result!=='string' || !result.trim()
        || (chain && result.length>4096)) throw new Error()
    meta.model_ms=Date.now()-started
    meta.seconds=meta.model_ms/1000
    write({...meta,output:result})
    current=null
    if (!chain) break
    waiting = Date.now()
    limit(75000)
  }
} catch {
  write({error:'failed'})
  process.exitCode=1
} finally {
  clearTimeout(timer)
  session?.close?.()
  input.close()
  process.stdin.destroy()
  try { rmSync(directory,{recursive:true,force:true,maxRetries:2}) } catch {}
}

// Loaded in each dedicated DSH host before its CLI. No other provider or redirects.
const {execFileSync}=require('node:child_process')
const {join}=require('node:path')
const original=globalThis.fetch
function alive(){
  if(!(Date.now()<Number(process.env.WORK_END)))return false
  try{process.kill(Number(process.env.WORK_PID),0);return true}catch{return false}
}
setInterval(()=>{if(!alive())process.exit(2)},1000).unref()
let count=0
function signal(data){process.stdout.write('DSH_WORK '+JSON.stringify(data)+'\n')}
function deny(reason){signal({fatal:reason});throw Error(reason)}
globalThis.fetch=async function(input,init={}){
  const url=new URL(input?.url??input)
  if(['127.0.0.1','localhost','[::1]'].includes(url.hostname))return original(input,init)
  if(url.origin!=='https://opencode.ai'||url.pathname!=='/inference/go/openai/v1/chat/completions'){
    signal({blocked:url.hostname,kind:url.pathname.endsWith('completions')?'completion':'other'})
    if(url.hostname==='opencode.ai'&&/^[a-z0-9/-]+$/.test(url.pathname))deny('endpoint_'+url.pathname)
    throw Error('Non-worker request disabled')
  }
  const body=JSON.parse(init.body??await input.clone().text())
  if(body.model!=='deepseek-v4.1-flash')deny('wrong_model')
  if(++count>1)deny('request_limit')
  // Return candidate code/text only. Do not expose host tools to generated code.
  for(const k of ['tools','tool_choice','parallel_tool_calls','functions','function_call'])delete body[k]
  for(const k of ['max_tokens','max_completion_tokens'])if(body[k])body[k]=Math.min(body[k],32768)
  if(!body.max_tokens&&!body.max_completion_tokens)body.max_tokens=32768
  body.thinking={type:'enabled'}
  body.reasoning_effort='high'
  const headers=new Headers(init.headers??input.headers)
  headers.delete('content-length')
  if(!alive())deny('deadline')
  try{
    const env=process.env
    execFileSync(env.FLEET_PY,[join(__dirname,'fleet.py'),'--root',env.FLEET_ROOT,'--agent',env.WORK_AGENT,'--model','opencode-go/'+body.model,'check',env.WORK_ID,env.WORK_EPOCH],{stdio:'ignore',windowsHide:true})
    if(env.FLEET_GUARD)execFileSync(env.FLEET_PY,[env.FLEET_GUARD,'--reserve','60'],{stdio:'ignore',windowsHide:true})
  }catch{deny('lost_or_denied')}
  signal({request:count})
  const response=await original(url,{...init,method:'POST',headers,body:JSON.stringify(body),redirect:'error'})
  signal({http:response.status})
  if([401,403,402,429].includes(response.status))deny('http_'+response.status)
  if(!response.ok||!response.headers.get('content-type')?.includes('event-stream'))return response
  // Observe only public output, never log thought tokens or the prompt.
  const decoder=new TextDecoder()
  let rest='',total=0,last=0,draft='',activity=0
  const stream=response.body.pipeThrough(new TransformStream({transform(chunk,controller){
    rest+=decoder.decode(chunk,{stream:true})
    const lines=rest.split('\n')
    rest=lines.pop()
    for(const line of lines){
      if(!line.startsWith('data:'))continue
      let event
      try{event=JSON.parse(line.slice(5))}catch{continue}
      const delta=event.choices?.[0]?.delta??event.delta
      if(delta&&Date.now()-activity>=5000){signal({active:true});activity=Date.now()}
      if(delta?.tool_calls||delta?.function_call||event.content_block?.type==='tool_use')deny('tool_denied')
      const out=delta?.content??delta?.text
      if(typeof out==='string'&&out){
        signal({publicChunk:out})
        total+=out.length
        draft=(draft+out).slice(0,6000)
        if(Date.now()-last>2000){signal({chars:total,draft});last=Date.now()}
      }
    }
    controller.enqueue(chunk)
  }}))
  return new Response(stream,{status:response.status,headers:response.headers})
}

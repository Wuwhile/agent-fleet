import {spawn,execFileSync} from 'node:child_process'
import {join,resolve} from 'node:path'
import {homedir,tmpdir} from 'node:os'
import {mkdirSync,readFileSync,writeFileSync,mkdtempSync,unlinkSync,rmSync} from 'node:fs'
import {setTimeout as sleep} from 'node:timers/promises'
import {once} from 'node:events'
import {createServer} from 'node:net'
import {apiSession} from './dsh-rpc.mjs'
import progress from './progress.cjs'

const emit=o=>console.log(JSON.stringify(o))
const reports=progress(emit)
const here=import.meta.dirname
const guard=()=>execFileSync(process.env.FLEET_PY,[resolve(here,'fleet.py'),'--root',process.env.FLEET_ROOT,'--agent',owner,'--model','opencode-go/deepseek-v4.1-flash','check',task,String(epoch)],{windowsHide:true,stdio:'ignore'})
import {createInterface} from 'node:readline'
const input=createInterface({input:process.stdin})
const {prompt,seconds,owner,key:task,epoch}=JSON.parse((await once(input,'line'))[0])
if(!owner||!task||!epoch||!(seconds>=15&&seconds<=240))throw Error('Missing active lease')
const parent=process.ppid
const end=Date.now()+seconds*1000
const home=mkdtempSync(join(tmpdir(),'dsh-work-'))
let child,exit,stage='profile',timer,failed
function stop(reason){failed=reason;child?.kill()}
input.on('close',()=>stop('parent_exit'))
async function run(){
  guard()
  const cwd=join(home,'work'),profile=join(home,'profiles/webtest')
  mkdirSync(cwd)
  mkdirSync(profile,{recursive:true})
  const base=join(homedir(),'.dsh')
  const raw=readFileSync(join(base,'profiles/webtest/cordis.patch.yml'),'utf8')
  const provider=raw.match(/^- id: llm-pi-ai\r?\n(?:[ \t]+.*\r?\n|[ \t]+.*$)*/m)?.[0]
  if(!provider?.includes('opencode-go:')||!provider.includes('apiKeyEnv: OPENCODE_GO_API_KEY'))throw Error()
  const model={provider:'opencode-go',model:'deepseek-v4.1-flash',reasoningEffort:'high'}
  const conf='- id: agent-default-model\n  name: "@deepseek-ai/dsh-agent-default-model"\n  config: '+JSON.stringify(model)+'\n'
  writeFileSync(join(profile,'cordis.patch.yml'),conf+provider+'\n- id: session-title-llm\n  disabled: true\n')
  writeFileSync(join(profile,'cordis.yml'),'[]\n')
  writeFileSync(join(profile,'package.json'),JSON.stringify({private:true,dependencies:{},dsh:{profile:{bundles:['@deepseek-ai/dsh-base','@deepseek-ai/dsh-web-app']}}}))
  const bin=process.env.DSH_BIN || 'D:/DeepSeek Harness'
  const cli=join(bin,'resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js')
  const server=createServer()
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const port=server.address().port
  await new Promise(r=>server.close(r))
  stage='credentials'
  const original=readFileSync(join(base,'.credentials.yaml'),'utf8')
  const ref=original.match(/^  OPENCODE_GO_API_KEY: [\w-]+$/m)?.[0]
  const version=original.match(/^version: \d+$/m)?.[0]
  if(!ref||!version)throw Error()
  const key=join(home,'.credentials.yaml')
  writeFileSync(key,version+'\nrefs:\n'+ref+'\nrecords: {}\n',{flag:'wx',mode:0o600})
  stage='launch'
  if(failed)throw Error()
  child=spawn(join(bin,'DeepSeek Harness.exe'),['--expose-internals','--require',join(here,'gate.cjs'),cli,'--profile','webtest','--no-open','--port',String(port)],{
    cwd,windowsHide:true,env:{...process.env,DSH_HOME:home,ELECTRON_RUN_AS_NODE:'1',WORK_END:String(end),
      WORK_PID:String(process.pid),WORK_AGENT:owner,WORK_ID:task,WORK_EPOCH:String(epoch)},stdio:['ignore','pipe','pipe']})
  exit=once(child,'exit')
  process.stdout.on('error',()=>stop('pipe_closed'))
  setInterval(()=>{try{process.kill(parent,0)}catch{stop('parent_exit')}},1000).unref()
  timer=setTimeout(()=>stop('deadline'),Math.max(1,end-Date.now()))
  let output='',pending='',requests=0
  child.stdout.setEncoding('utf8')
  child.stdout.on('data',chunk=>{
    output=(output+chunk).slice(-16384)
    const lines=(pending+chunk).split('\n')
    pending=lines.pop()
    for(const line of lines){
      const hit=line.match(/DSH_WORK (\{.*\})/)
      if(!hit)continue
      const event=JSON.parse(hit[1])
      if(typeof event.publicChunk==='string'){reports.push(event.publicChunk);continue}
      if(event.request)requests++
      emit(event)
      if(event.fatal)stop(event.fatal)
    }
  })
  child.stderr.on('data',chunk=>{output=(output+chunk).slice(-16384)})
  let url
  for(let i=0;i<150&&child.exitCode===null;i++){
    url=output.match(/http:\/\/127\.0\.0\.1:\d+\/\?token=\S+/)?.[0]
    if(url)break
    await sleep(150)
  }
  if(!url||new URL(url).port!==String(port))throw Error()
  const log=join(home,'connect.tmp')
  writeFileSync(log,url,{flag:'wx',mode:0o600})
  stage='connect'
  const api=await apiSession(log)
  unlinkSync(log)
  const rpc=(name,request)=>api.rpc('session/'+name,{request})
  stage='create'
  const {sessionId}=await rpc('create',{cwd,agentPreset:'standard'})
  if(!sessionId)throw Error()
  stage='selectModel'
  await rpc('selectModel',{sessionId,...model})
  emit({stage:'selected',...model})
  stage='prompt'
  guard()
  await rpc('prompt',{requestId:crypto.randomUUID(),sessionId,mode:'queue',content:[{type:'text',text:prompt}],clientTimeZone:'Asia/Shanghai'})
  stage='events'
  let seen=0,answer=''
  while(Date.now()<end&&child.exitCode===null&&!failed){
    const res=await rpc('events',{address:{kind:'session',sessionId},maxMessages:500})
    const events=res.events??res.entries??res.items??res.records??[]
    for(const entry of events.slice(seen)){
      const ev=entry.event??entry,d=ev.data??ev
      const parts=d.message?.content??d.content
      if(ev.type==='assistant/message'){
        const text=Array.isArray(parts)?parts.filter(x=>x.type==='text').map(x=>x.text).join(''):typeof parts==='string'?parts:''
        if(text)answer=text
      }
      if(ev.type==='tool/call'||ev.type==='error'||ev.type==='turn/fail'){stage='turn_failed';throw Error()}
      if(ev.type==='turn/end'){
        stage=requests?'empty_answer':'no_guarded_request'
        if(!answer||!requests||failed||d.error)throw Error()
        return reports.finish(answer)
      }
    }
    seen=events.length
    await sleep(600)
  }
  throw Error()
}
let result
try{result=await run()}
catch{process.exitCode=1}
finally{
  clearTimeout(timer)
  input.removeAllListeners('close')
  input.close()
  process.stdin.destroy()
  if(child){child.kill();await exit.catch(()=>{})}
  rmSync(home,{recursive:true,force:true,maxRetries:4,retryDelay:200})
}
if(!process.exitCode&&result&&!failed)emit({result})
else{emit({error:failed??stage});process.exitCode=1}

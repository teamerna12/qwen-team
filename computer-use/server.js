'use strict'
const fs=require('node:fs'),https=require('node:https'),crypto=require('node:crypto')
const {spawn}=require('node:child_process')
process.chdir(__dirname)
const local='10.83.16.47', peer='10.83.50.179', port=8843
const token=process.argv.includes('--keep-session')?fs.readFileSync('private/access.txt','utf8').trim().split(' ').pop():crypto.randomBytes(24).toString('base64url')
if(!/^[A-Za-z0-9_-]{32}$/.test(token))throw Error('Invalid access code')
const tls={key:fs.readFileSync('private/server.key'),cert:fs.readFileSync('private/server.pem'),minVersion:'TLSv1.2'}
const worker=spawn(process.env.SystemRoot+'\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',['-NoProfile','-NonInteractive','-File',__dirname+'\\desktop.ps1'],{windowsHide:true,stdio:['pipe','pipe','inherit']})
worker.on('exit',()=>process.exit(1))
const queue=[]
require('node:readline').createInterface({input:worker.stdout}).on('line',line=>{
 const {ok,fail,timer}=queue.shift()
 clearTimeout(timer)
 try{const obj=JSON.parse(line);if(obj.error)throw Error(obj.error);ok(obj)}catch(e){fail(e)}
})
function desktop(data){
 return new Promise((ok,fail)=>{
  queue.push({ok,fail,timer:setTimeout(()=>worker.kill(),15000)})
  worker.stdin.write(Buffer.from(JSON.stringify(data)).toString('base64')+'\n')
 })
}
const {plan}=require('./planner')
const {events,record}=require('./events')
const sessions=require('./sessions')('private/sessions.json')
const rules=require('./permissions').permissions('private/permissions.json',scope=>work.validScope(scope))
const library=require('./playbooks').playbooks('dataset')
const agent=require('./engine').engine({desktop,plan,record,rules,library})
const apiOwner=crypto.createHash('sha256').update('api:'+token).digest('hex')
const work=require('./work-queue').workQueue(agent,'private/work-queue.json',owner=>owner===apiOwner||sessions.validDigest(owner))
function dispatch(){
 try{work.tick()}catch{console.error('Queue unavailable')}
}
// Share a short-lived capture across viewers. No capture timer runs without a viewer.
const {gesture}=require('./manual')
const frames=new Map()
let preview,sending=false
async function monitor(previous,client){
 if(!preview){
  const started=Date.now()
  preview=desktop({action:'screen'}).then(({image,id})=>({
   frameKey:crypto.randomUUID(),at:started,image,id
  })).finally(()=>setTimeout(()=>{preview=null},140))
 }
 const {id,...frame}=await preview
 if(agent.owns(client)){
  frames.set(frame.frameKey,{id,client,at:frame.at})
  while(frames.size>24)frames.delete(frames.keys().next().value)
 }
 return {...frame,image:frame.frameKey===previous?undefined:frame.image}
}
// Send only invalidations. Each browser fetches its own authorized state.
const viewers=new Map()
let lastUpdate=''
function publish(){
 if(!viewers.size)return
 const s=agent.state()
 const stamp=JSON.stringify([work.revision(),s.id,s.status,s.active,s.ticket,s.manual,s.suspended,s.history.length])
 const changed=stamp!==lastUpdate
 lastUpdate=stamp
 for(const [res,v] of viewers){
  if(!sessions.lookup(v.id,v.address)){viewers.delete(res);res.end();continue}
  if((changed||Date.now()-v.last>15000)&&!res.writableNeedDrain){
   res.write(changed?'data: change\n\n':': keepalive\n\n')
   v.last=Date.now()
  }
 }
}
setInterval(()=>{agent.tick();dispatch();publish()},250)
const cookieName='__Host-qwenDesk'
const flags='; Path=/; HttpOnly; Secure; SameSite=Strict'
function setSessionCookie(res,key,duration){
 const age=duration==='forever'?400*86400:duration
 res.appendHeader('Set-Cookie',cookieName+'='+key+flags+(age?'; Max-Age='+age:''))
}
const refreshed=new WeakMap()
setInterval(()=>{sessions.prune();try{rules.prune()}catch{console.error('Cannot prune sessions')}},60000).unref()
async function handle(req,res){
 const send=(code,value,type='application/json')=>{
  res.writeHead(code,{'Content-Type':type,'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'self'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
  res.end(type==='application/json'?JSON.stringify(value):value)
 }
 if(!['127.0.0.1',peer].includes(req.socket.remoteAddress))return send(403,{})
 if(req.method==='GET'&&['/','/app.js','/library.js'].includes(req.url))return send(200,fs.readFileSync(req.url==='/'?'index.html':req.url.slice(1)),req.url==='/'?'text/html; charset=utf-8':'text/javascript; charset=utf-8')
 const id=(req.headers.cookie||'').split(/;\s*/).find(v=>v.startsWith(cookieName+'='))?.slice(cookieName.length+1)
 const address=req.socket.remoteAddress
 if(req.method==='GET'&&req.url==='/updates'){
  if(!sessions.lookup(id,address)||req.headers['sec-fetch-site']!=='same-origin')return send(401,{})
  res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-store','X-Accel-Buffering':'no'})
  res.write('retry: 2500\ndata: ready\n\n')
  viewers.set(res,{id,address,last:Date.now()})
  res.on('close',()=>viewers.delete(res))
  return
 }
 if(req.method!=='POST'||req.headers['content-type']!=='application/json')return send(401,{})
 const bearer=req.headers.authorization==='Bearer '+token
 const browser=req.headers['x-qwen-ui']==='1'&&req.headers.origin==='https://'+req.headers.host
 if(req.url==='/logout'&&browser){
  sessions.revoke(id)
  publish();rules.prune()
  res.setHeader('Set-Cookie',cookieName+'=; Max-Age=0'+flags)
  return send(200,{ok:true})
 }
 if(!bearer&&!(browser&&sessions.lookup(id,address)))return send(401,{})
 let body=''
 req.setEncoding('utf8')
 for await(const chunk of req){body+=chunk;if(body.length>8000)return send(413,{})}
 const d=JSON.parse(body)
 const session=browser&&sessions.lookup(id,address)
 if(req.url==='/login'||req.url==='/duration'){
  if(!browser||(req.url==='/login'?!bearer:!session))return send(401,{})
  const duration=d.duration??28800
  const issued=sessions.issue(id,address,duration,req.url==='/duration')
  if(!issued)return send(400,{})
  if(req.url==='/login'){publish();rules.prune()}
  setSessionCookie(res,issued.key,duration)
  return send(200,{duration,until:issued.until})
 }
 if(!bearer&&!session)return send(401,{})
 const owner=session?crypto.createHash('sha256').update(id).digest('hex'):apiOwner
 let space=d.space??'main'
 if(space!=='main'&&(typeof space!=='string'||!/^[a-f0-9-]{36}$/.test(space)))return send(400,{})
 const scope=work.scope(owner,space)
 if(req.url==='/playbooks')return send(200,library.manage(d))
 if(req.url==='/reference'){
  const png=agent.preview(d.ticket)
  return png?send(200,{png}):send(409,{})
 }
 if(req.url==='/chats'){
  if(d.task!==undefined&&(typeof d.task!=='string'||d.task.length>2000))return send(400,{})
  const result=work.chats(owner,d.id,d.task)
  return result?send(200,result):send(409,{})
 }
 if(req.url==='/permissions'||req.url==='/permissions/remove'){
  if(req.url==='/permissions/remove'&&!rules.remove(scope,d.id))return send(409,{})
  return send(200,rules.list(scope))
 }
 if(req.url==='/state'&&session?.duration==='forever'&&Date.now()-(refreshed.get(session)||0)>3600000){
  setSessionCookie(res,id,session.duration)
  refreshed.set(session,Date.now())
 }
 const client=typeof d.client==='string'&&/^[\da-f-]{36}$/.test(d.client)?d.client:null
 if(['/models','/models/select','/models/lookup','/models/install','/models/cancel'].includes(req.url)){
  const models=require('./models')
  try{
   if(req.url==='/models/lookup')return send(200,await models.lookup(d.repo))
   if(req.url==='/models/select'){
    const state=agent.state(client)
    if(state.active||state.suspended)return send(200,{error:'หยุดงานก่อนเปลี่ยนโมเดล'})
    models.select(d.id)
   }
   if(req.url==='/models/install')models.install(d)
   if(req.url==='/models/cancel')models.cancel()
   return send(200,models.status())
  }catch(e){return send(200,{error:/^[ก-๙]/.test(e.message)?e.message:'ทำรายการไม่ได้ ตรวจสอบไฟล์หรือการเชื่อมต่อ Hugging Face'})}
 }
 if(req.url==='/state')agent.heartbeat(client)
 if(req.url==='/input'){
  const f=frames.get(d.frame),input=gesture(d.input)
  if(!input)return send(400,{})
  if(!agent.owns(client)||sending||!f||f.client!==client||Date.now()-f.at>2500)return send(409,{})
  sending=true
  try{
   await desktop({...input,action:'manual',id:f.id})
   return send(200,{ok:true})
  }catch{return send(409,{})}finally{sending=false}
 }
 if(req.url==='/stop'){
  if(!work.stop(d.current))return send(409,{})
 }
 else if(req.url==='/queue'){
  space=work.change(owner,space,d.op,d)
  if(!space)return send(409,{})
  if(d.op==='delete')rules.forgetSpace(d.space??'main')
 }
 else if(req.url==='/take'){
  if(!agent.take(client,!work.view(owner,space).running))return send(409,{})
  frames.clear()
 }else if(req.url==='/leave'||req.url==='/resume'){
  if(!agent.leave(client,req.url==='/resume',typeof d.note==='string'?d.note.trim().slice(0,500):''))return send(409,{})
  frames.clear()
 }
 else if(req.url==='/start'){
  if(typeof d.task!=='string'||!d.task.trim()||d.task.length>2000)return send(400,{})
  if(!work.change(owner,space,'start',d))return send(409,{})
 }else if(req.url==='/approve'||req.url==='/decision'){
  if(req.url==='/decision'&&typeof d.mode!=='string')return send(400,{})
  const save=['text','photo'].includes(d.learn)?d.learn:undefined
  if(!agent.approve(d.ticket,d.mode,work.scope(owner,work.view(owner,space).running||space),save))return send(409,{})
 }else if(req.url==='/live'){
  if(d.monitor!==true)return send(200,agent.view(d.frame))
  try{return send(200,await monitor(d.frame,client))}
  catch{return send(503,{})}
 }
 else if(req.url==='/log')return send(200,events.slice().reverse())
 else if(req.url!=='/state')return send(404,{})
 if(req.url!=='/state')publish()
 const workState=work.view(owner,space)
 const state=agent.state(client,work.scope(owner,workState.running||space))
 const visible=agent.ownerScope()&&!workState.running&&!state.manual&&!state.suspended?{status:'พร้อมรับงาน',history:[]}:state
 send(200,{...visible,work:workState,events:events.slice(-12).reverse(),now:Date.now(),duration:session?.duration,sessionUntil:session?.until})
}
let listening=0
for(const address of ['127.0.0.1',local]){
 const server=https.createServer(tls,(req,res)=>handle(req,res).catch(()=>res.writeHead(400).end()))
 server.on('connection',socket=>{if(!['127.0.0.1',peer].includes(socket.remoteAddress))socket.destroy()})
 server.requestTimeout=10000
 server.listen(port,address,()=>{
  console.log('Listening',address,port)
  if(++listening===2)writeAccess()
 })
}
function writeAccess(){
fs.writeFileSync('private/access.txt', 'https://'+local+':'+port+'/\r\nSHA-256  '+new crypto.X509Certificate(tls.cert).fingerprint256+'\r\nAccess code  '+token+'\r\n')
fs.writeFileSync('private/pid',String(process.pid))
}




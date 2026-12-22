'use strict'
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto')
const {spawn}=require('node:child_process')
const {setTimeout:delay}=require('node:timers/promises')
const root=path.resolve(__dirname,'../models'),pref=path.join(__dirname,'private/model.json')
const defaultModel='Qwen4-35B-A3B'
const hash=s=>crypto.createHash('sha256').update(s).digest('hex')
const projector=name=>/mmproj/i.test(path.basename(name))
const bin=path.resolve(__dirname,'../bin')
function serverFor(file,local=process.env.LOCALAPPDATA){
 // The bundled mtmd in b13002 cannot load the Muse Glimmer 1.5 projector.
 if(local&&path.isAbsolute(local)&&/^Muse-Glimmer-1\.5-/i.test(path.basename(file))){
  const exe=path.join(local,'QwenTeam','Muse-Glimmer-Trial','runtime','llama-server.exe')
  if(fs.existsSync(exe)){
   const env={...process.env}
   const key=Object.keys(env).find(k=>k.toUpperCase()==='PATH')||'PATH'
   env[key]=bin+path.delimiter+(env[key]||'')
   return {exe,env}
  }
 }
 return {exe:path.join(bin,'llama-server.exe')}
}
function groups(names){
 const all=new Set(names),models=[]
 for(const name of names){
  if(/(^|\/)(dflash|draft)\//i.test(name))continue
  if(!/\.gguf$/i.test(name)||projector(name)||/^(mtp[-_]|dflash[-_]|draft[-_]|lora)|multilingual-fix/i.test(path.basename(name)))continue
  const split=name.match(/-(\d{5})-of-(\d{5})\.gguf$/i)
  if(split&&split[1]!=='00001')continue
  const count=split?Number(split[2]):1
  const files=count<=names.length?Array.from({length:count},(_,i)=>split?name.replace(split[0],split[0].replace('00001',String(i+1).padStart(5,'0'))):name):[]
  models.push({name,files,complete:!!files.length&&files.every(f=>all.has(f))})
 }
 return models
}
function inventory(dir=root,localFiles){
 const rows=[]
 function scan(folder){
  const entries=fs.readdirSync(folder,{withFileTypes:true})
  const names=entries.filter(e=>e.isFile()&&/\.gguf$/i.test(e.name)).map(e=>e.name)
  const vision=names.filter(projector)
  if(localFiles&&names.length)localFiles.push(names.map(name=>({name,size:fs.statSync(path.join(folder,name)).size})))
  for(const m of groups(names)){
   const file=path.join(folder,m.name)
   const proxy=path.relative(dir,file).replaceAll('\\','/')==='Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf'
   const mm=proxy?vision.find(n=>n==='mmproj-Qwen4-35B-A3B-Q8_0.gguf'):vision[0]
   const reason=!m.complete?'ไฟล์ไม่ครบ':!mm?'ไม่มี mmproj':!proxy&&vision.length>1?'มีหลาย mmproj':''
   let label=m.name.replace(/(-00001-of-\d+)?\.gguf$/i,'')
   if(folder!==dir&&/^(?:UD-)?I?Q\d[\w.-]*$/i.test(label))label=path.basename(folder)+' • '+label.toUpperCase()
   rows.push({id:proxy?defaultModel:hash(file),file,mm:mm&&path.join(folder,mm),label,reason})
  }
  for(const e of entries)if(e.isDirectory()&&!e.name.startsWith('.'))scan(path.join(folder,e.name))
 }
 scan(dir)
 return rows.sort((a,b)=>Number(b.id===defaultModel)-Number(a.id===defaultModel))
}
let selected=fs.existsSync(pref)?JSON.parse(fs.readFileSync(pref,'utf8')).id:defaultModel
let runtime,idle
function stop(){
 clearTimeout(idle)
 runtime?.child.kill()
 runtime=null
}
process.on('exit',stop)
function select(id){
 if(!inventory().some(m=>m.id===id&&!m.reason))throw Error('เลือกโมเดลนี้ไม่ได้')
 fs.writeFileSync(pref+'.tmp',JSON.stringify({id}))
 fs.renameSync(pref+'.tmp',pref)
 stop()
 selected=id
}
async function chat(body,signal){
 let url='http://127.0.0.1:8080',model=selected
 const headers={'Content-Type':'application/json'}
 if(selected!==defaultModel){
  const m=inventory().find(x=>x.id===selected&&!x.reason)
  if(!m)throw Error('Model unavailable')
  if(!runtime){
   const key=crypto.randomUUID()
   model='cu-'+crypto.randomUUID()
   const {exe,env}=serverFor(m.file)
   const child=spawn(exe,['-m',m.file,'--mmproj',m.mm,'--alias',model,'--host','127.0.0.1','--port','18843','--api-key',key,'-c','16384','--fit','on','--jinja'],{env,windowsHide:true,stdio:'ignore'})
   runtime={child,key,model}
   const clear=()=>{if(runtime?.child===child)runtime=null}
   child.once('error',clear).once('exit',clear)
  }
  const current=runtime
  clearTimeout(idle)
  idle=setTimeout(stop,600000).unref()
  url='http://127.0.0.1:18843'
  model=current.model
  headers.Authorization='Bearer '+current.key
  while(true){
   await delay(500,null,{signal})
   if(runtime!==current)throw Error('Model unavailable')
   const res=await fetch(url+'/v1/models',{headers,signal}).catch(()=>null)
   if(res?.ok&&(await res.json()).data?.some(x=>x.id===model))break
   await res?.body?.cancel().catch(()=>{})
  }
 }
 return fetch(url+'/v1/chat/completions',{method:'POST',signal,headers,body:JSON.stringify({...body,model})})
}

const hub='https://huggingface.co'
const catalogs=new Map()
let job=null
async function gpuInfo(){
 try{
  const exe=path.join(process.env.SystemRoot,'System32','nvidia-smi.exe')
  const run=require('node:util').promisify(require('node:child_process').execFile)
  const {stdout}=await run(exe,['--query-gpu=name,memory.total,memory.free','--format=csv,noheader,nounits'],{windowsHide:true,timeout:1800})
  const [name,total,free]=stdout.trim().split(/\r?\n/)[0].split(/,\s*/)
  if(+total>0&&+free>=0&&+free<=+total)return {name,total:total*2**20,free:free*2**20}
 }catch{}
 return null
}
function recommend(models,vision,gpu){
 for(const m of models)delete m.projector
 if(!gpu)return {gpu:null}
 // Size is a proxy for precision within one model family. Leave space for KV and image processing.
 const budget=Math.max(0,gpu.total-Math.max(3*2**30,gpu.total*0.15))
 const family=name=>path.basename(name).toLowerCase().replace(/\.gguf$/,'')
  .replace(/(^|[-_.])mmproj([-_.]|$)/,'$1').replace(/(?:^|[-_.])(?:ud-)?(?:i?q\d|bf16|f16|fp16|f32|nvfp4).*$/,'').replace(/[-_.]+$/,'')
 let best=null
 for(const m of models){
  const candidates=vision.filter(v=>!family(v.name)||family(v.name)===family(m.name))
  const fit=candidates.filter(v=>v.size+m.size<=budget).sort((a,b)=>b.size-a.size)
  if(!fit.length)continue
  m.projector=fit[0].name
  if(!best||m.size>best.size)best=m
 }
 return {gpu,budget,recommended:best?.name}
}
async function lookup(input){
 const repo=String(input).trim().replace(/^https:\/\/huggingface\.co\//,'').replace(/\/$/,'')
 if(!/^[\w-][\w.-]{0,95}\/[\w-][\w.-]{0,95}$/.test(repo)||repo.includes('..'))throw Error('ระบุชื่อเป็น owner/repo')
 const res=await fetch(hub+'/api/models/'+repo+'?blobs=true',{signal:AbortSignal.timeout(9000)})
 if(!res.ok)throw Error('เปิดคลังไม่ได้ • HTTP '+res.status)
 const {sha,siblings}=await res.json()
 if(!/^[a-f0-9]{40}$/.test(sha))throw Error('ตรวจสอบรุ่นไม่ได้')
 const files=new Map(siblings.filter(f=>/^[\w. /+-]+\.gguf$/i.test(f.rfilename)&&!f.rfilename.includes('..')&&/^[a-f0-9]{64}$/.test(f.lfs?.sha256)&&Number.isSafeInteger(f.size)&&f.size>0).map(f=>[f.rfilename,f]))
 const names=[...files.keys()]
 const models=groups(names).filter(m=>m.complete)
 const vision=names.filter(projector)
 if(!models.length||!vision.length)throw Error('ต้องมีทั้ง GGUF และ mmproj ในคลังเดียวกัน')
 const key=crypto.randomUUID()
 if(catalogs.size>=10)catalogs.delete(catalogs.keys().next().value)
 catalogs.set(key,{repo,sha,files,models,vision})
 const weights=models.map(m=>({name:m.name,parts:m.files.map(name=>({name,size:files.get(name).size})),size:m.files.reduce((n,f)=>n+files.get(f).size,0)}))
 const projectors=vision.map(name=>({name,size:files.get(name).size}))
 return {key,models:weights,vision:projectors,...recommend(weights,projectors,await gpuInfo())}
}
async function download(c,names,dest,state){
 const tmp=fs.mkdtempSync(path.join(path.dirname(dest),'.install-'))
 try{
  for(const name of names){
   const meta=c.files.get(name)
   const res=await fetch(hub+'/'+c.repo+'/resolve/'+c.sha+'/'+name.split('/').map(encodeURIComponent).join('/'),{signal:state.controller.signal})
   if(!res.ok)throw Error('HTTP '+res.status)
   const digest=crypto.createHash('sha256')
   let size=0,magic=Buffer.alloc(0)
   const file=await fs.promises.open(path.join(tmp,path.basename(name)),'wx')
   try{
    for await(const chunk of res.body){
     size+=chunk.length
     if(size>meta.size)throw Error('size')
     if(magic.length<4)magic=Buffer.concat([magic,chunk]).subarray(0,4)
     digest.update(chunk)
     await file.writeFile(chunk)
     state.bytes+=chunk.length
    }
   }finally{await file.close()}
   if(size!==meta.size||magic.toString()!=='GGUF'||digest.digest('hex')!==meta.lfs.sha256)throw Error('checksum')
  }
  state.controller.signal.throwIfAborted()
  fs.renameSync(tmp,dest)
 }finally{fs.rmSync(tmp,{recursive:true,force:true})}
}
function install({key,model,mm}){
 const c=catalogs.get(key),m=c?.models.find(x=>x.name===model)
 if(job?.running||!m||!c.vision.includes(mm))throw Error('ตรวจสอบรายการใหม่อีกครั้ง')
 const names=[...m.files,mm]
 if(names.some(n=>!/^[-\w+][\w.+ -]*\.gguf$/i.test(path.basename(n))||/^(con|prn|aux|nul|com\d|lpt\d)\./i.test(path.basename(n))))throw Error('ชื่อไฟล์ไม่รองรับ')
 const dest=path.join(root,'hf-'+hash(JSON.stringify([c.repo,c.sha,names])).slice(0,20))
 if(fs.existsSync(dest))throw Error('ติดตั้งชุดนี้แล้ว')
 const total=names.reduce((n,f)=>n+c.files.get(f).size,0)
 const disk=fs.statfsSync(root)
 if(total+2**30>disk.bavail*disk.bsize)throw Error('พื้นที่ว่างไม่พอ')
 const state=job={controller:new AbortController(),running:true,total,bytes:0,message:'กำลังดาวน์โหลด'}
 download(c,names,dest,state).then(()=>state.message='ติดตั้งแล้ว เลือกโมเดลด้านบนเพื่อใช้งาน',()=>state.message=state.controller.signal.aborted?'ยกเลิกแล้ว':'ติดตั้งไม่สำเร็จ ตรวจสอบเครือข่าย พื้นที่ และไฟล์ GGUF').finally(()=>state.running=false)
}
function status(){
 const {running,bytes,total,message}=job||{}
 const localFiles=[]
 return {selected,models:inventory(root,localFiles).map(({id,label,reason})=>({id,label,reason})),localFiles,running,bytes,total,message}
}
module.exports={chat,select,status,lookup,install,cancel:()=>job?.controller.abort(),groups,inventory,download,recommend,serverFor}


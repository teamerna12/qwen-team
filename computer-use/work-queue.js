'use strict'
const fs=require('node:fs')
const {chatStore,writeJson}=require('./chat-store')
const {randomUUID}=require('node:crypto')
const main='main'
const validName=name=>typeof name==='string'&&name.trim()&&name.length<=60
const initial=()=>({spaces:[],waiting:[],running:null})
const key=(owner,id)=>id===main?owner:owner+':'+id
// Results are newest first. Keep recent exchanges within the model's input budget.
function conversation(results){
 const turns=[]
 let remaining=6000
 for(const row of results){
  if(row.forgotten||remaining<250||turns.length>=30)break
  if(!['จบงาน','ต้องการข้อมูลเพิ่ม'].includes(row.status))continue
  const question=row.task.slice(0,Math.min(2000,remaining-150))
  const answer=(row.note||'').slice(0,remaining-question.length-100)
  turns.push({user:question,assistant:answer,status:row.status,
   truncated:question.length<row.task.length||answer.length<(row.note||'').length||undefined})
  remaining-=question.length+answer.length+100
 }
 return turns.reverse()
}
function workQueue(agent,file,valid){
 let data=file&&fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):initial()
 const store=file&&chatStore(file,conversation)
 const find=(db,id)=>db.spaces.find(s=>s.id===id)
 const paused=(db,id)=>db.pauses.includes(id)
 function pause(db,id,on=true){
  db.pauses=db.pauses.filter(p=>p!==id)
  if(on)db.pauses.push(id)
 }
 let revision=randomUUID()
 function writeQueue(db){
  if(file)writeJson(file,{pauses:db.pauses,waiting:db.waiting,running:db.running})
 }
 function refresh(){
  if(store)data.spaces=store.list()
 }
 const legacy=data.spaces||[]
 data.pauses=[...new Set((data.pauses||[]).map(p=>p.id||p))]
 data.spaces=[]
 refresh()
 for(const s of legacy){
  let id=store.previous(s.profile||s.owner,s.id)
  if(!find(data,id)&&s.results){
   id=find(data,s.id)?id:s.id
   const chat={id,name:s.name,results:s.results}
   store.save(chat);data.spaces.push(chat)
  }
  if(s.paused)pause(data,id)
  for(const item of [data.running,...data.waiting]){
   if(item?.owner===s.owner&&item.space===s.id)item.space=id
  }
 }
 if(legacy.length)writeQueue(data)
 function save(next){
  if(store){
   for(const s of next.spaces){
    const old=find(data,s.id)
    if(!old||old.name!==s.name||old.results.length!==s.results.length||
       old.results[0]?.forgotten!==s.results[0]?.forgotten)store.save(s)
   }
   writeQueue(next)
  }
  data=next
  revision=randomUUID()
 }
 function ensure(db,id){
  let s=find(db,id)
  if(!s&&id===main){
   s={id,name:'งานหลัก',results:[]}
   db.spaces.push(s)
  }
  return s
 }
 function complete(db,status,note){
  const item=db.running,s=find(db,item.space)
  if(s){
   s.results.unshift({id:item.id,task:item.task,auto:item.auto,status,note,at:Date.now()})
   const awaitingReply=status==='ต้องการข้อมูลเพิ่ม'&&!db.waiting.some(w=>w.space===item.space)
   if(status!=='จบงาน'&&!awaitingReply)pause(db,item.space)
  }
  db.running=null
 }
 // Never replay a desktop action or launch an unattended backlog on recovery.
 if(data.running||data.waiting.length){
  const recovered=structuredClone(data)
  if(recovered.running){
   const {space,id}=recovered.running
   const s=find(recovered,space)
   if(!s||s.results[0]?.id===id)recovered.running=null
   else complete(recovered,'ถูกขัดจังหวะเมื่อรีสตาร์ต')
  }
  for(const item of recovered.waiting)pause(recovered,item.space)
  save(recovered)
 }
 function tick(){
  const state=agent.state()
  if(data.running){
   if(state.active||state.suspended||state.manual)return
   refresh()
   const db=structuredClone(data)
   complete(db,state.status,state.action?.note)
   save(db)
  }
  if(state.active||state.suspended||state.manual)return
  if(!data.waiting.length)return
  refresh()
  const i=data.waiting.findIndex(w=>find(data,w.space)&&!paused(data,w.space))
  if(i<0)return
  const db=structuredClone(data),[item]=db.waiting.splice(i,1)
  db.running=item
  save(db)
  const memory=conversation(find(db,item.space).results)
  if(!agent.start(item.task,item.auto,key(item.owner,item.space),memory)){
   const failed=structuredClone(db)
   complete(failed,'เริ่มงานไม่ได้')
   save(failed)
  }
 }
 function change(owner,id,op,d){
  if(!valid(owner)||d.revision!==undefined&&d.revision!==revision)return false
  refresh()
  const db=structuredClone(data),s=ensure(db,id)
  if(!s)return false
  const own=w=>w.space===id
  const index=db.waiting.findIndex(w=>own(w)&&w.id===d.id)
  switch(op){
   case 'new':{
    if(!validName(d.name)||db.spaces.length>=20)return false
    id=randomUUID()
    db.spaces.push({id,name:d.name.trim(),results:[]})
    break
   }
   case 'rename':
    if(!validName(d.name))return false
    s.name=d.name.trim()
    break
   case 'delete':
    if(db.running?.space===id||db.waiting.some(w=>w.space===id))return false
    if(id===main&&!find(data,id))return false
    db.spaces.splice(db.spaces.indexOf(s),1)
    pause(db,id,false)
    id=main
    break
   case 'pause':pause(db,id);break
   case 'forget':
    if(db.running?.space===id)return false
    for(const row of s.results)row.forgotten=true
    break
   case 'resume':pause(db,id,false);break
   case 'clear':db.waiting=db.waiting.filter(w=>!own(w));break
   case 'remove':
    if(index<0)return false
    db.waiting.splice(index,1)
    break
   case 'up':{
    if(index<0)return false
    const prev=db.waiting.slice(0,index).findLastIndex(own)
    if(prev<0)return false
    ;[db.waiting[prev],db.waiting[index]]=[db.waiting[index],db.waiting[prev]]
    break
   }
   case 'start':{
    if(typeof d.task!=='string'||!d.task.trim()||d.task.length>2000)return false
    const request=typeof d.request==='string'&&/^[a-f0-9-]{36}$/.test(d.request)?d.request:randomUUID()
    if([db.running,...db.waiting].some(w=>w&&own(w)&&w.id===request)||s.results.some(r=>r.id===request))return id
    if(db.waiting.length>=50)return false
    db.waiting.push({id:request,owner,space:id,task:d.task.trim(),auto:d.auto===true,created:Date.now()})
    break
   }
   default:return false
  }
  save(db)
  if(op==='delete'&&store)store.remove(s.id)
  tick()
  return id
 }
 function view(owner,id){
  refresh()
  const own=data.spaces.slice()
  if(!own.some(s=>s.id===main))own.unshift({id:main,name:'งานหลัก',paused:false,results:[]})
  const selected=own.find(s=>s.id===id)||own[0]
  const running=data.running
  const spaces=own.map(s=>({id:s.id,name:s.name,paused:paused(data,s.id),busy:data.running?.space===s.id,queued:data.waiting.some(w=>w.space===s.id),count:data.waiting.filter(w=>w.space===s.id).length}))
  const waiting=data.waiting.filter(w=>w.space===selected.id).map(({id,task,auto})=>({id,task,auto}))
  return {revision,spaces,selected:selected.id,saved:!!find(data,selected.id),waiting,results:selected.results.slice(0,30),memoryCount:conversation(selected.results).length,running:running?.space,current:running?.id}
 }
 function chats(owner,id,task){
  const {spaces}=view(owner,main)
  const running=data.running
  const active=running?{id:running.id,task:running.task,auto:running.auto,status:agent.state().status}:null
  const list=[]
  for(const s of spaces){
   if(id&&s.id!==id)continue
   const results=find(data,s.id)?.results||[]
   const waiting=data.waiting.filter(w=>w.space===s.id)
   const current=running?.space===s.id?active:null
   const items=[...(current?[current]:[]),...waiting,...results]
   const match=task?items.find(item=>item.task===task):items[0]
   if(task&&!match)continue
   if(id===s.id)return {...s,current,waiting:waiting.map(({id,task,auto})=>({id,task,auto})),results}
   list.push({...s,running:!!current,completed:results.length,preview:match?.task.slice(0,160)})
  }
  return id?null:list
 }
 return {tick,change,view,chats,
  revision:()=>revision,
  scope(owner,id){return key(owner,id)},
  validScope(scope){
   const [owner,id]=scope.split(':')
   return valid(owner)&&(!id||!!find(data,id))
  },
  stop(current){
   if(current!==undefined&&current!==(data.running?.id??null))return false
   agent.stop()
   refresh()
   const db=structuredClone(data)
   if(db.running)complete(db,'หยุดโดยผู้ใช้')
   for(const w of db.waiting)pause(db,w.space)
   save(db)
   return true
  }
 }
}
module.exports={workQueue}

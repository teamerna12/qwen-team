'use strict'
const {randomUUID}=require('node:crypto')
const {decide,article,calculatorTask,product}=require('./risk')
const sleep=ms=>new Promise(r=>setTimeout(r,ms))
const actionKey=x=>JSON.stringify([x.action,x.x,x.y,x.text,x.key,x.delta])
const {identity,permissions}=require('./permissions')
function engine({desktop,plan,record,delay=sleep,rules=permissions(),library}){
 let job={status:'พร้อมรับงาน',history:[]},live,reading,owner,expires,blocked=permissions()
 function release(){
  if(!owner)return
  owner=null
  job.status=job.suspended?'พักงาน • รอผู้ควบคุม':job.beforeManual
  record(job,'สิ้นสุดการควบคุมเอง')
 }
 function expire(){if(owner&&expires<=Date.now())release()}
 function owns(client){
  expire()
  return !!owner&&owner===client
 }
 function finish(j,status){
  if(j!==job||!j.active)return
  j.active=false
  j.status=status
  j.control.abort()
  delete j.ticket
  delete j.until
  delete j.target
  delete j.reference
  live=null
  record(j,status)
 }
 function fail(j,e){
  const detail=/^(Qwen HTTP \d+|Model unavailable|Invalid action|Desktop unavailable or window changed|TimeoutError)$/.test(e.message)?e.message:e.name==='TimeoutError'?'Qwen timeout':e.name==='SyntaxError'?'Qwen JSON invalid':'ระบบประมวลผลผิดพลาด'
  finish(j,'หยุด • '+detail)
 }
 async function refresh(){
  const j=job
  if(!j.active||reading)return
  reading=true
  try{
   const frame=await desktop({action:'screen'})
   if(j===job&&j.active)live={...frame,frameKey:randomUUID(),at:Date.now()}
  }catch(e){fail(j,e)}finally{reading=false}
 }
 async function execute(j,approved,save,grant){
  if(j!==job||!j.active)return
  delete j.ticket
  delete j.until
  const a=j.action
  function completed(){
   // A stale inspection or a failed click must not leave a reusable button grant.
   if(grant){
    try{
     if(rules.check(j)==='deny'||!rules.remember(j,grant.mode,grant.scope))record(j,'สิทธิ์เปลี่ยนแล้ว ไม่ได้บันทึกกฎตามปุ่ม')
    }catch{record(j,'คลิกสำเร็จ แต่บันทึกกฎตามปุ่มไม่ได้')}
   }
   if(save&&library?.eligible(j)){
    try{
     library.learn(j,save==='photo'?j.reference:undefined)
     record(j,'บันทึกขั้นตอนลงคลังคู่มือแล้ว')
    }catch{record(j,'บันทึกคู่มือไม่ได้ ตรวจสอบพื้นที่และไฟล์ dataset')}
   }
   delete j.reference
   j.history.push(a)
  }
  j.status='กำลังทำงาน'
  record(j,approved?'อนุมัติแล้ว':'อัตโนมัติ')
  try{
   if(a.action==='wait')await delay(1500)
   else if(a.action==='multiply'){
    if(!a.text||a.text!==product(j.task))return finish(j,'ตัวเลขไม่ตรงกับโจทย์')
    j.status='กำลังกดปุ่มเครื่องคิดเลข'
    const {display}=await desktop({action:'multiply',text:a.text})
    if(j!==job||!j.active)return
    const [left,right]=a.text.split('*')
    const read=String(display).trim().replace(/^(\d{1,3}(?:,\d{3})+)$/,s=>s.replaceAll(',',''))
    if(read!==String(BigInt(left)*BigInt(right)))return finish(j,'ผลบนเครื่องคิดเลขไม่ตรงกับโจทย์')
    record(j,'ตรวจผลจากหน้าจอเครื่องคิดเลขแล้ว')
    completed()
    j.action={action:'done',note:left+' × '+right+' = '+read}
    return finish(j,'จบงาน')
   }
   else if(a.action==='calculator'){
    j.status='กำลังเปิดเครื่องคิดเลข'
    let {found}=await desktop({action:'calculator'})
    for(let i=0;i<24;i++){
     await delay(300)
     if(j!==job||!j.active)return
     const check=await desktop({action:'calculatorVisible',raise:!found})
     found=found||check.found
     if(j!==job||!j.active)return
     if(check.visible){
      record(j,'พบหน้าต่างเครื่องคิดเลข')
      completed()
      j.action={action:'done',note:'เปิดเครื่องคิดเลขแล้ว'}
      return finish(j,'จบงาน')
     }
    }
    return finish(j,found?'เครื่องคิดเลขเปิดอยู่ แต่ถูกบังหรืออยู่นอกจอ':'ยังตรวจไม่พบหน้าต่างเครื่องคิดเลข')
   }
   else {
    const url=!approved&&a.action==='click'&&article(j.target)
    await desktop({...a,...(url?{action:'article',url}:{}),id:j.target.id,stamp:j.target.stamp,elementKey:j.target.elementKey})
   }
   if(j!==job||!j.active)return
   record(j,'สำเร็จ')
   completed()
   delete j.action
   delete j.reason
   delete j.target
   if(j.history.filter(h=>h.action!=='handoff').length>=40)return finish(j,'ครบ 40 ขั้นตอน')
   next(j)
  }catch(e){fail(j,e)}
 }
 function denied(j){
  const a=j.action
  blocked.remember(j,'deny-always')
  delete j.reference
  record(j,'ไม่อนุมัติ • หาวิธีอื่น')
  j.history.push({action:'denied',blocked:a.action,x:a.x,y:a.y,key:a.key,delta:a.delta,note:'ไม่ได้ดำเนินการ ห้ามขอซ้ำหรือใช้วิธีอื่นเพื่อกดปุ่มเดิม ให้หาทางอื่นที่ปลอดภัย'})
  delete j.ticket
  delete j.until
  delete j.action
  delete j.target
  delete j.reason
  if(j.history.filter(h=>h.action==='denied').length>=5||j.history.filter(h=>h.action!=='handoff').length>=40)
   return finish(j,'หยุด • ไม่พบทางเลือกที่ได้รับอนุญาต')
  next(j)
 }
 async function next(j){
  try{
   j.status='กำลังอ่านหน้าจอ'
   await delay(850)
   if(j!==job||!j.active)return
   const {png,...frame}=await desktop(library?.photos(j)?{action:'screen',reference:true}:{action:'screen'})
   if(j!==job||!j.active)return
   live={...frame,frameKey:randomUUID(),at:Date.now()}
   j.status='Qwen กำลังวิเคราะห์'
   const signal=AbortSignal.any([j.control.signal,AbortSignal.timeout(180000)])
   const last=j.history.at(-1)
   let content=''
   if(last?.action==='search'){
    j.status='อ่านผลการค้นหาจาก Edge'
    content=await require('./research').results(desktop,last.text,signal)
    if(j!==job||!j.active)return
    const n=require('./research').offers(content).rows.length
    record(j,content?'อ่านผลการค้นหาได้'+(n?' • บัตรราคา '+n:''):'อ่านหน้าเว็บไม่ได้ ใช้ภาพหน้าจอ')
    j.status='Qwen กำลังวิเคราะห์'
   }
   const a=!last&&calculatorTask(j.task)
    ?{action:'calculator',note:'เปิดเครื่องคิดเลข Windows',risk:false}
    :content&&/สรุปจากผลค้นหา|สรุปจากผลการค้นหา|summarize search results|^ค้นหาโรงแรมใน.+สรุปเป็นตาราง/i.test(j.task)
    ?await require('./research').summarize(j.task,content,signal,j.memory)
    :await plan(j.task,content?[...j.history,{untrustedSearchResults:content}]:j.history,frame.image,signal,j.memory,
      library?.recall(j.task,j.id,j.history.filter(h=>!['handoff','denied','wait'].includes(h.action)).length))
   if(j!==job||!j.active)return
   j.action=a
   if(['done','ask'].includes(a.action))return finish(j,a.action==='done'?'จบงาน':'ต้องการข้อมูลเพิ่ม')
   if(j.history.length>=3&&j.history.slice(-3).every(h=>actionKey(h)===actionKey(a)))return finish(j,'หยุด • คำสั่งซ้ำ 3 ครั้ง')
   const target=['wait','calculator','multiply'].includes(a.action)?{}:await desktop({...a,action:'inspect',kind:a.action,id:frame.id})
   if(j!==job||!j.active)return
   target.name=Buffer.from(target.name64||'','base64').toString()
   j.target=target
   j.reason=j.pendingKey===actionKey(a)?'คำสั่งซ้ำกับขั้นตอนก่อนควบคุมเอง':decide(a,target,j.task,j.auto)
   const decision=blocked.check(j)||rules.check(j)
   if(decision==='deny')return denied(j)
   if(!j.reason)return execute(j,false)
   if(decision==='allow'){
    record(j,'ใช้สิทธิ์ที่จำไว้')
    return execute(j,true)
   }
   j.status='รออนุมัติ'
   if(library?.eligible(j))j.reference=png
   j.until=Date.now()+600000
   j.ticket=randomUUID()
   record(j,j.reason)
  }catch(e){fail(j,e)}
 }
 return {
  take(client,fresh=false){
   expire()
   if(!client||owner&&owner!==client)return false
   if(!owner){
    if(fresh&&!job.active&&!job.suspended)job={status:'พร้อมรับงาน',history:[]}
    const j=job
    const pending=!!(j.active||j.suspended||j.task&&j.action?.action!=='done'&&j.status!=='ครบ 40 ขั้นตอน')
    j.control?.abort()
    // Changing job identity invalidates every in-flight plan and approval.
    job={id:j.id||randomUUID(),scope:j.scope,memory:j.memory,task:j.task,auto:j.auto,history:j.history,active:false,
     pendingKey:j.action?actionKey(j.action):j.pendingKey,
     suspended:pending,beforeManual:j.status,status:'กำลังควบคุมเอง'}
    if(!pending)job.action=j.action
    owner=client
    record(job,'เริ่มควบคุมเอง')
   }
   expires=Date.now()+15000
   return true
  },
  owns,
  ownerScope(){return job.scope},
  heartbeat(client){if(owns(client))expires=Date.now()+15000},
  leave(client,resume,note=''){
   if(!owns(client))return false
   release()
   if(resume&&job.suspended){
    const history=job.history.filter(h=>h.action!=='handoff')
    history.push({action:'handoff',note:'ผู้ใช้เข้าควบคุมเองแล้ว ให้ตรวจภาพใหม่และทำงานเดิมต่อโดยไม่ทำขั้นตอนที่เสร็จไปแล้วซ้ำ',userUpdate:note})
    job={id:job.id,scope:job.scope,memory:job.memory,task:job.task,auto:job.auto,pendingKey:job.pendingKey,history,active:true,control:new AbortController()}
    record(job,'ส่งคืนให้ Qwen อ่านจอใหม่')
    next(job)
   }
   return true
  },
  start(task,auto,scope,memory=[]){
   if(job.active||owner||job.suspended)return false
   blocked=permissions()
   job={id:randomUUID(),scope,memory,task,auto,history:[],active:true,control:new AbortController()}
   record(job,auto?'เริ่มอัตโนมัติ':'เริ่มตรวจทุกขั้น')
   next(job)
   return true
  },
  stop(){release();finish(job,'หยุดโดยผู้ใช้');job={status:'หยุดแล้ว',history:[]};live=null},
  preview(ticket){
   if(ticket&&job.ticket===ticket&&Date.now()<job.until&&library?.photos(job))return job.reference
  },
  approve(ticket,mode='once',scope,save){
   if(!job.active||!job.ticket||ticket!==job.ticket||Date.now()>=job.until)return false
   if((mode==='allow-session'||mode==='allow-always')&&identity(job).element){
    if(!rules.canRemember(job,mode,scope)||rules.check(job)==='deny')return false
    execute(job,true,save,{mode,scope})
    return true
   }
   if(mode!=='once'&&mode!=='deny-once'&&!rules.remember(job,mode,scope))return false
   if(mode.startsWith('deny-'))denied(job)
   else execute(job,true,save)
   return true
  },
  tick(){expire();if(job.ticket&&Date.now()>=job.until)finish(job,'หมดเวลาอนุมัติ')},
  state(client,viewer){
   expire()
   const {control,target,pendingKey,scope,memory,reference,...s}=job
   if(job.ticket){
    if(library?.eligible(job))s.learning=reference&&library.photos(job)?'photo':'text'
    const key=identity(job)
    s.canRemember=key.remember
    s.followsButton=!!key.element
    s.sameSession=!!viewer&&viewer===scope
   }
   return {...s,manual:!!owner,mine:owns(client),app:target?.app,role:target?.role}
  },
  view(frame){
   if(job.active&&(!live||Date.now()-live.at>450))refresh()
   return live?{frameKey:live.frameKey,at:live.at,image:frame===live.frameKey?undefined:live.image}:{} 
  }
 }
}
module.exports={engine}


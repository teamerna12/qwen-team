'use strict'
const fs=require('node:fs'),path=require('node:path')
const {randomUUID}=require('node:crypto')
const {readAtraq}=require('./atraq')
const {sensitive}=require('./risk')
const defaults={learn:true,photos:true,retrieve:true,visual:true}
const secret=/password|passcode|otp|log.?in|sign.?in|secret|token|api.?key|bearer|credentials?|รหัสผ่าน|เข้าสู่ระบบ|เลขบัตร|บัตรเครดิต|[^\s]+@[^\s]+|\d{9,}/i
const segmenter=new Intl.Segmenter('th',{granularity:'word'})
const ignore=new Set('ช่วย เปิด ดู หา ค้นหา ให้ จาก ใน ที่ ของ บน หน่อย การ แล้ว กับ และ ทำ กด คลิก เข้า ไป ครับ ค่ะ open show the and for click please a to in on'.split(' '))
function words(text){
 return new Set(Array.from(segmenter.segment(text.toLowerCase()),x=>x.segment).filter(w=>w.length>1&&!ignore.has(w)&&/[\p{L}\d]/u.test(w)))
}
function score(query,book){
 const title=words(book.title),note=words(book.note)
 let points=0
 for(const word of query){
  if(['atraq','ata','admin'].includes(word)&&book.source==='atraq')continue
  if(title.has(word))points+=3
  else if(note.has(word))points++
 }
 if(book.source==='atraq'){
  if(query.has('atraq')||query.has('ata'))return points?points+2:0
  if(points<6&&!['bom','routing','hierarchy','mask','วัสดุ'].some(w=>query.has(w)&&title.has(w)))return 0
 }
 return points
}
function playbooks(root=path.join(__dirname,'dataset'),importScreens=readAtraq){
 const file=path.join(root,'playbooks.json'),images=path.join(root,'images')
 let data={version:1,revision:0,settings:{...defaults},playbooks:[]}
 let fault=''
 function imagePath(name){
  if(!/^images\/[a-f0-9-]{36}_step\d+\.png$/.test(name))throw Error('ชื่อไฟล์รูปไม่ถูกต้อง')
  return path.join(root,name)
 }
 function commit(playbooks,settings=data.settings){
  if(fault)throw Error(fault)
  if(playbooks.length>200)throw Error('คลังเต็ม 200 รายการ กรุณาลบคู่มือที่ไม่ใช้')
  const next={version:1,revision:data.revision+1,settings,playbooks}
  fs.writeFileSync(file+'.tmp',JSON.stringify(next,null,2)+'\n',{mode:0o600})
  fs.renameSync(file+'.tmp',file)
  data=next
 }
 try{
  fs.mkdirSync(images,{recursive:true})
  if(fs.existsSync(file)){
   const saved=JSON.parse(fs.readFileSync(file,'utf8'))
   if(saved.version!==1||!Number.isSafeInteger(saved.revision)||!Array.isArray(saved.playbooks)||
    Object.keys(defaults).some(k=>typeof saved.settings[k]!=='boolean'))throw Error()
   for(const book of saved.playbooks){
    if(typeof book.title!=='string'||typeof book.note!=='string'||!Array.isArray(book.steps)||typeof book.id!=='string'||typeof book.enabled!=='boolean')throw Error()
    for(const step of book.steps)if(step.image)imagePath(step.image)
   }
   data=saved
  }else commit([])
 }catch{fault='อ่านคลังไม่ได้ ตรวจสอบ dataset/playbooks.json และสิทธิ์ของโฟลเดอร์'}
 function photo(name){
  const bytes=fs.readFileSync(imagePath(name))
  if(bytes.length>4194304||bytes.toString('hex',0,8)!=='89504e470d0a1a0a')throw Error('รูปเสียหาย')
  return bytes.toString('base64')
 }
 function manage(d={}){
  try{
   if(fault)throw Error(fault)
   const {playbooks:books,settings}=data
   const book=books.find(b=>b.id===d.id)
   let message=''
   if(!d.op)return data
   if(d.op==='preview'){
    const {task}=d
    if(typeof task!=='string'||!task.trim()||task.length>2000)throw Error('กรอกคำสั่งที่ต้องการทดสอบไม่เกิน 2,000 ตัวอักษร')
    if(!settings.retrieve)return {guides:[],message:'เปิด “ใช้คู่มือแนะนำขั้นตอน (RAG)” ก่อนทดสอบ'}
    if(secret.test(task))return {guides:[],message:'คำสั่งอาจมีข้อมูลส่วนตัว กรุณานำข้อมูลนั้นออกก่อนทดสอบ'}
    const result=recall(task.trim())
    return result?{guides:result.guides}:{guides:[],message:'ไม่พบคู่มือที่เปิดใช้งานและตรงกับคำสั่งนี้'}
   }
   if(d.op==='photo'){
    const name=book?.steps.find(s=>s.image&&s.image===d.image)?.image
    if(!name)throw Error('ไม่พบรูป')
    return {png:photo(name)}
   }
   if(d.revision!==data.revision)return {error:'คลังมีการเปลี่ยนแปลง กรุณาโหลดใหม่'}
   if(d.op==='settings'){
    if(!Object.hasOwn(defaults,d.key)||typeof d.value!=='boolean')throw Error('ค่าไม่ถูกต้อง')
    commit(books,{...settings,[d.key]:d.value})
   }else if(d.op==='atraq'){
    const source=importScreens()
    if(!source.length)throw Error('ไม่พบหน้าจอที่รองรับในคู่มือ ATRAQ')
    const added=source.filter(row=>!books.some(b=>b.id===row.id)).map(row=>({...row,updated:Date.now()}))
    if(added.length)commit([...added,...books])
    message='นำเข้า '+added.length+' รายการ · มีอยู่แล้ว '+(source.length-added.length)
   }else if(d.op==='save'){
    if(d.id&&!book)throw Error('ไม่พบคู่มือ')
    const title=d.title?.trim(),note=d.note?.trim()
    if(!title||title.length>240||typeof note!=='string'||note.length>1500||(!note&&!book?.steps.length))throw Error('ตรวจสอบชื่อและเนื้อหาคู่มือ')
    const edited={...book||{id:randomUUID(),source:'manual',steps:[],enabled:true},title,note,updated:Date.now()}
    commit([edited,...books.filter(b=>b!==book)])
   }else if(book&&d.op==='toggle'){
    commit(books.map(b=>b===book?{...b,enabled:!b.enabled}:b))
   }else if(book&&['delete','removePhoto'].includes(d.op)){
    const names=book.steps.map(s=>s.image).filter(n=>n&&(d.op==='delete'||n===d.image))
    if(d.op==='removePhoto'&&!names.length)throw Error('ไม่พบรูป')
    const steps=book.steps.map(s=>names.includes(s.image)?{...s,image:undefined}:s)
    commit(d.op==='delete'?books.filter(b=>b!==book):books.map(b=>b===book?{...b,steps}:b))
    for(const name of names){
     try{fs.rmSync(imagePath(name),{force:true})}
     catch{message='ลบข้อมูลแล้ว แต่ลบรูปบนดิสก์ไม่ได้ กรุณาตรวจ dataset/images'}
    }
   }else throw Error('ไม่พบรายการ')
   return {...data,message}
  }catch(e){return {error:/^[ก-๙]/.test(e.message)?e.message:'ทำรายการไม่ได้ ตรวจสอบไฟล์ต้นทางและสิทธิ์อ่านเขียน'}}
 }
 function eligible(j){
  const a=j.action,c=j.target
  return !fault&&data.settings.learn&&!c.password&&!secret.test(j.task)&&!secret.test(a.note||'')&&
   !sensitive.test(c.name||'')&&!secret.test(c.name||'')&&!['type','wait'].includes(a.action)
 }
 function photos(j){
  return !fault&&data.settings.learn&&data.settings.photos&&!secret.test(j.task)&&!j.history.some(h=>h.action==='type')&&
   data.playbooks.reduce((n,b)=>n+b.steps.filter(s=>s.image).length,0)<500
 }
 function learn(j,png){
  if(!eligible(j))return
  const books=data.playbooks,existing=books.find(b=>b.id===j.id)
  const book=existing||{id:j.id,source:'approval',title:j.task.trim().slice(0,240),note:'',enabled:true,steps:[]}
  const {action,key,delta,x,y}=j.action
  const {app,role,name}=j.target
  const buttonLabel=action==='click'&&role==='Text'&&j.target.buttonLabel===true
  const control=buttonLabel||['MenuItem','Button','TabItem','CheckBox','RadioButton'].includes(role)?name?.slice(0,80):undefined
  const step={action,app,role,control,key,delta,x,y,at:Date.now()}
  if(png&&photos(j)){
   const bytes=Buffer.from(png,'base64')
   if(bytes.toString('hex',0,8)!=='89504e470d0a1a0a'||bytes.length>4194304)throw Error('Invalid PNG')
   step.image='images/'+j.id+'_step'+(book.steps.length+1)+'.png'
   fs.writeFileSync(imagePath(step.image),bytes,{flag:'wx',mode:0o600})
  }
  try{
   commit([{...book,steps:[...book.steps,step],updated:step.at},...books.filter(b=>b!==existing)])
  }catch(e){
   if(step.image)fs.rmSync(imagePath(step.image),{force:true})
   throw e
  }
 }
 function recall(task,jobId,index=0){
  if(fault||!data.settings.retrieve||secret.test(task))return
  const query=words(task),text=task.toLowerCase()
  const available=data.playbooks.filter(b=>b.enabled&&b.id!==jobId)
  // A named screen should not compete with other panels sharing generic menu terms.
  const screens=available.filter(b=>b.source==='atraq'&&b.title.toLowerCase()
   .replace(/^atraq · /,'').split(' — ').some(name=>name.length>=3&&text.includes(name)))
  const matches=available.filter(b=>b.source!=='atraq'||!screens.length||screens.includes(b))
   .map(book=>({book,points:score(query,book)})).filter(m=>m.points>=3)
   .sort((a,b)=>b.points-a.points||b.book.updated-a.book.updated).slice(0,2)
  if(!matches.length)return
  let png
  const guides=matches.map(({book})=>{
   const start=Math.max(0,Math.min(index-1,book.steps.length-5))
   const steps=book.steps.slice(start,start+5).map((s,i)=>{
    const n=start+i
    let pictured=false
    if(data.settings.visual&&!png&&s.image&&n===Math.min(index,book.steps.length-1)){
     try{png=photo(s.image);pictured=true}catch{/* Keep text usable if a PNG is missing. */}
    }
    const {action,app,role,control,key,delta}=s
    return {step:n+1,action,app,role,control,key,delta,pictured}
   })
   return {title:book.title,note:book.note.slice(0,650),steps}
  })
  return {guides,png}
 }
 return {manage,learn,recall,eligible,photos}
}
module.exports={playbooks}

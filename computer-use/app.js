'use strict'
const $=id=>document.getElementById(id)
const workspace=$('workspace'),dock=$('dock'),screenImg=$('screen')
let space=sessionStorage.getItem('deskSpace')||localStorage.getItem('deskLastSpace')||'main',workState,workSignature='',sendingTask=false
let token='',connected=false,paused=false,active=false,ticket,click,frame,last=0,epoch=0,seq=0,expanded=false,busy=false
async function api(path,data={}){
 const headers={'X-Qwen-UI':'1','Content-Type':'application/json'}
 if(path==='login')headers.Authorization='Bearer '+token
 const r=await fetch('/'+path,{method:'POST',headers,body:JSON.stringify({...data,space,client}),signal:AbortSignal.timeout(12000)})
 if(!r.ok)throw Error(r.status===401?'รหัสไม่ถูกต้อง':r.status===409?'งานหรือคำอนุมัติเปลี่ยนแล้ว':'HTTP '+r.status)
 return r.json()
}
function label(id,text,icon){
 const el=$(id)
 el.title=text;el.setAttribute('aria-label',text)
 if(icon)el.querySelector('use').setAttribute('href','#'+icon)
}
let pausedBeforeReview=null
function setPaused(value){
 if(paused===value)return
 paused=value
 clearView()
 label('toggle',paused?'เปิดภาพสด':'พักภาพสด',paused?'play':'pause')
 if(!paused)wake()
}
function clearView(){
 resetInput()
 epoch++;frame=undefined;last=0
 screenImg.hidden=true;screenImg.removeAttribute('src')
 dockContrast()
 $('marker').hidden=true;$('approve').disabled=true

 $('hint').textContent=paused?'พักภาพสดอยู่':'กำลังรับภาพหน้าจอ'
 $('pausedInfo').hidden=!paused
 updateManual()
 overlay()
}
let stream,dirty=false,lastSync=0
function syncLabel(){
 const stale=Date.now()-lastSync>4000
 const online=!stale&&stream?.readyState===1
 $('queueSync').textContent=stale?'ข้อมูลอาจไม่ล่าสุด':online?'สด':'ตรวจเป็นระยะ'
 $('queueSync').classList.toggle('online',online)
 $('jobCounts').classList.toggle('stale',stale)
}
function refreshState(){
 if(!connected)return
 if(busy||document.hidden){dirty=true;return}
 dirty=false
 command('state')
}
function watchQueue(){
 if(!window.EventSource)return
 stream=new EventSource('/updates')
 stream.onmessage=()=>{syncLabel();refreshState()}
 stream.onerror=syncLabel
}
function disconnect(){
 clearStepPreview()
 stream?.close();stream=null;dirty=false;lastSync=0
 localStorage.removeItem('deskReconnect')
 $('library').close()
 $('approvals').close()
 for(const button of document.querySelectorAll('.manager .pending')){button.hidden=true;button.textContent=''}
 $('settings').close()
 $('workDialog').close()
 $('chats').close()
 $('nextTask').value='';$('workError').textContent=''
 for(const id of ['sideList','spaceList','waitingList','workResults','runningTask'])$(id).replaceChildren()
 $('stopResult').textContent=''
 $('jobCounts').textContent='กำลังตรวจสอบคิว'
 $('sideNew').disabled=true;workState=null;workSignature='';sessionStorage.removeItem('deskSpace')
 releaseControl()
 seq++;token='';connected=active=paused=expanded=busy=false;ticket=click=null
 pausedBeforeReview=null
 clearView()
 workspace.hidden=true;$('gate').hidden=false
 $('drawer').hidden=true;$('error').textContent=''
 $('taskList').replaceChildren();$('taskSearch').value=''
 for(const id of ['log','result','reason','action'])$(id).textContent=''
 $('task').value='';$('task').style.height='';$('more').textContent='ดูย้อนหลัง'
 label('toggle','พักภาพสด','pause')
 if(document.fullscreenElement)document.exitFullscreen().catch(()=>{})
 wide(false);fold(false);dockContrast()
}
function previewReady(){
 return !!last&&Date.now()-last<3000&&!paused&&!document.hidden&&!screenImg.hidden
}
let approving=false,canRemember=false,sameSession=false
const decisions=$('decisions').querySelectorAll('button')
function overlay(){
 const current=previewReady()
 for(const button of decisions){
  const mode=button.dataset.mode
  button.disabled=!ticket||approving||(!current&&!mode.startsWith('deny-'))||
   (mode.startsWith('allow-')&&!canRemember)||(mode.endsWith('-session')&&!sameSession)
 }
 $('resumePreview').hidden=!paused||!ticket
 const hint=approving?'กำลังส่งคำตอบ…':paused?'ภาพสดหยุดอยู่ เปิดภาพสดเพื่อตรวจสอบก่อนอนุมัติ':
  !current?'กำลังรอภาพล่าสุดก่อนเปิดให้อนุมัติ…':pausedBeforeReview?
  'เปิดภาพสดชั่วคราว ตรวจสอบเป้าหมายก่อนอนุมัติ แล้วระบบจะพักภาพอีกครั้ง':'ตรวจสอบภาพและเป้าหมายให้ตรงกับคำสั่งก่อนอนุมัติ'
 if(ticket&&$('approvalHint').textContent!==hint)$('approvalHint').textContent=hint
 $('marker').hidden=!current||!click||screenImg.hidden
 if($('marker').hidden)return
 const w=screenImg.naturalWidth,h=screenImg.naturalHeight
 const zoom=Math.min(screenImg.clientWidth/w,screenImg.clientHeight/h)
 $('marker').style.left=(screenImg.clientWidth/2+(click.x/1000-.5)*w*zoom)+'px'
 $('marker').style.top=(screenImg.clientHeight/2+(click.y/1000-.5)*h*zoom)+'px'
}
function showLog(rows){
 $('log').textContent=rows.map(r=>new Date(r.time).toLocaleString('th-TH')+'  ·  '+r.job+'  #'+r.step+'  '+r.action+'  '+r.event).join('\n')||'ยังไม่มีประวัติ'
}
function update(s){
 if(s.sessionUntil!==undefined&&!$('remember').disabled)showDuration(s.duration,s.sessionUntil)
 const wasActive=active,fresh=!connected
 connected=true;active=!!s.active
 $('gate').hidden=true;workspace.hidden=false
 workspace.append($('error'));$('error').textContent=''
 syncControl(s)
 if(s.work)renderWork(s)
 lastSync=Date.now();syncLabel()
 dock.classList.toggle('working',active||!!s.suspended||!!s.ticket)
 dock.classList.toggle('notice',!!s.status&&!['พร้อมรับงาน','หยุดแล้ว','จบงาน','หยุดโดยผู้ใช้'].includes(s.status))
 if((active&&!wasActive)||s.ticket||s.suspended)setDetails(false)
 const locked=!!(active||s.manual||s.suspended)
 if(task.disabled!==locked)for(const button of $('taskList').querySelectorAll('.reuse'))button.disabled=locked
 $('auto').disabled=task.disabled=locked
 syncDraft()
 const writeLabel=locked?'เพิ่มงานเข้าคิว':'เขียนคำสั่ง'
 if($('writeNow').textContent!==writeLabel){
  $('writeNow').textContent=writeLabel
  $('writeNow').setAttribute('aria-controls',locked?'workDialog':'composer')
  $('pauseNote').textContent=locked?'พักเฉพาะภาพบนจอ คุณเพิ่มงานเข้าคิวได้โดยไม่ต้องเปิดภาพสด':'สั่งงานได้โดยไม่ต้องเปิดภาพสด งานเดิมยังทำต่อได้'
 }
 if(active)$('auto').checked=s.auto
 modeHelp()
 $('status').textContent=mine&&suspended?'ฝากข้อความให้ Qwen':s.status+(active?' · '+(s.auto?'อัตโนมัติ':'ตรวจทุกขั้น')+' · '+s.history.filter(h=>h.action!=='handoff').length+'/40':'')

 const latest=s.work?.results[0]
 const message=(s.work&&!s.work.running&&!s.active&&!s.suspended?[latest?.task,latest?.note||latest?.status]:
  [s.task,s.history.at(-1)?.note,s.action?.note]).filter(Boolean).join('\n\n')||'ยังไม่มีผลลัพธ์'
 if($('result').textContent!==message)$('result').textContent=message
 if(!expanded)showLog(s.events||[])
 if((fresh||wasActive&&!active)&&!s.suspended&&!s.manual){
  fold(active||localStorage.getItem('deskFold')==='1')
  dockContrast()
  $('drawer').hidden=true
 }
 if(s.ticket&&ticket!==s.ticket){
  $('saveStep').checked=!!s.learning
  $('chats').close()
  $('workDialog').close()
  pausedBeforeReview??=paused
  setPaused(false)
  closeSmallPanel();fold(false);$('drawer').hidden=true
 }else if(!s.ticket&&!mine&&pausedBeforeReview!==null){
  setPaused(pausedBeforeReview)
  pausedBeforeReview=null
 }
 const decisionChanged=ticket!==s.ticket
 if(decisionChanged||s.learning!=='photo')clearStepPreview()
 ticket=s.ticket
 const pendingName=s.work?.spaces.find(x=>x.id===s.work.running)?.name
 for(const button of document.querySelectorAll('.manager .pending')){
  button.hidden=!ticket
  const text=ticket?'ตรวจคำขออนุมัติ'+(pendingName?' · '+pendingName:'')+' ›':''
  if(button.textContent!==text)button.textContent=text
 }
 if(approvals.open){
  if(ruleSpace!==space||(decisionChanged&&!ticket))loadRules()
  else ruleHint()
 }
 $('stepOptions').hidden=!s.learning
 $('previewStep').hidden=s.learning!=='photo'
 $('saveStep').value=s.learning||''
 $('saveStepLabel').textContent=s.learning==='photo'?'เก็บคำสั่ง ขั้นตอน และภาพตอน AI วางแผนในคลังร่วม':'เก็บคำสั่งและขั้นตอนในคลังร่วม'
 canRemember=!!s.canRemember
 sameSession=!!s.sameSession
 if(ticket)$('permissionHint').textContent=[
  s.followsButton?'ถ้าจำสิทธิ์ ระบบจะตามปุ่มเดิมได้แม้ย้ายตำแหน่ง เฉพาะคำสั่งและหน้าต่างเดิม':
  !canRemember?'ขั้นตอนนี้ให้อนุมัติได้ทีละครั้งเพื่อความปลอดภัย':
  s.action?.action==='click'?'จำการคลิกเฉพาะคำสั่ง เป้าหมาย และพิกัดเดิม':'จำการอนุมัติเฉพาะคำสั่งและเป้าหมายเดิม',
  !sameSession?'สิทธิ์เซสชันใช้ได้จากเซสชันที่เริ่มงานเท่านั้น':'',
  'เมื่อปฏิเสธ Qwen จะหาวิธีอื่น กฎถาวรใช้ทั้งเครื่อง ลบได้ในเมนูจัดการ Approved'
 ].filter(Boolean).join(' • ')
 $('review').hidden=!ticket
 $('reason').textContent=ticket?[pendingName,s.reason,s.app,s.role,'เหลือ '+Math.ceil((s.until-s.now)/1000)+' วินาที'].filter(Boolean).join(' · '):''
 $('action').textContent=ticket?JSON.stringify(s.action,null,2):''
 click=ticket&&s.action?.action==='click'?s.action:null
 overlay()
 if(fresh){wake();watchQueue()}
}
async function command(path,data){
 const n=++seq
 busy=true
 try{
  const s=await api(path,data)
  if(n!==seq)return
  if(path==='start'){
   saveTasks([data.task,...readTasks().filter(t=>t!==data.task)].slice(0,50))
   if(data.fromQueue)$('nextTask').value=''
   else{$('drawer').hidden=true;fold(true);$('task').value='';$('task').style.height=''}
  }
  update(s)
  return true
 }catch(e){
  if(n!==seq)return
  if(e.message==='รหัสไม่ถูกต้อง')disconnect()
  if(!connected)$('login').append($('error'))
  $('error').textContent=e.message
  if($('workDialog').open)$('workError').textContent=e.message==='งานหรือคำอนุมัติเปลี่ยนแล้ว'?'ทำรายการไม่ได้ โปรดตรวจคิวล่าสุดก่อนลองอีกครั้ง (สูงสุด 20 เซสชันและ 50 งานรอ)':e.message
  if(path!=='state'&&e.message==='งานหรือคำอนุมัติเปลี่ยนแล้ว')dirty=true
  $('approve').disabled=true
 }finally{if(n===seq){busy=false;overlay();if(dirty&&!document.hidden)refreshState()}}
}
$('login').onsubmit=async e=>{
 e.preventDefault()
 const submit=$('login').querySelector('button')
 submit.disabled=loginDuration.disabled=true
 token=$('code').value.trim();$('code').value=''
 try{
  const session=await api('login',{duration:selectedDuration($('loginDuration'))})
  token=''
  showDuration(session.duration,session.until)
  saveReconnect()
  await command('state')
 }catch(err){$('login').append($('error'));$('error').textContent=err.message}
 finally{token='';submit.disabled=loginDuration.disabled=false}
}
$('prompt').onsubmit=e=>{
 e.preventDefault()
 if(!task.disabled&&task.value.trim())submitWork(false)
}
const task=$('task')
for(const target of document.querySelectorAll('.destination'))target.textContent='เครื่องปลายทาง '+$('hostName').textContent
$('draftHost').textContent=$('hostName').textContent
function syncDraft(){
 const empty=!task.value.trim()
 $('start').disabled=empty||task.disabled||sendingTask||changingWork
 $('draftInfo').hidden=empty||task.disabled
}
function modeHelp(){
 const mode=$('auto').checked?'อัตโนมัติ · ถามเมื่อจำเป็น':'ขออนุมัติทีละขั้นตามสิทธิ์'
 if($('draftMode').textContent!==mode)$('draftMode').textContent=mode
 for(const [id,output] of [['auto','autoHelp'],['nextAuto','queueHelp']]){
  const msg=$(id).checked?'Qwen ทำขั้นตอนความเสี่ยงต่ำเอง และขออนุมัติเมื่อจำเป็นตามสิทธิ์ที่ตั้งไว้':'Qwen ขออนุมัติก่อนลงมือแต่ละขั้น ยกเว้นขั้นที่มีสิทธิ์อนุมัติไว้แล้ว'
  if($(output).textContent!==msg)$(output).textContent=msg
 }
}
$('auto').addEventListener('change',modeHelp)
$('nextAuto').addEventListener('change',modeHelp)
modeHelp()
function renderWork(s){
 const w=workState=s.work
 space=w.selected
 sessionStorage.setItem('deskSpace',space)
 localStorage.setItem('deskLastSpace',space)
 const current=w.spaces.find(x=>x.id===space)
 const running=w.spaces.find(x=>x.id===w.running)
 const count=w.spaces.reduce((sum,x)=>sum+x.count,0)
 const state=s.suspended?'พักงาน 1':s.ticket?'รออนุมัติ 1':'กำลังทำงาน '+(s.active||w.running?1:0)
 const summary=state+' · รอคิว '+count
 if($('jobCounts').textContent!==summary)$('jobCounts').textContent=summary
 $('sideCount').textContent=count+(current.paused?' Ⅱ':'')
 $('openQueue').title='เซสชันและคิวงาน • '+current.name
 $('sessionsButton').title='ดูเซสชันแชต • '+current.name
 const signature=JSON.stringify([w,s.status,s.task,s.ticket,s.history.length,s.active,s.suspended])
 if(signature===workSignature)return
 workSignature=signature
 $('sideNew').disabled=false
 const focused=document.activeElement?.dataset.spaceId
 $('sideList').replaceChildren(...w.spaces.map(x=>{
  const b=document.createElement('button'),name=document.createElement('span')
  b.dataset.spaceId=x.id
  b.title=name.textContent=x.name
  b.append(name)
  if(x.id===space)b.setAttribute('aria-current','true')
  if(x.count||x.paused||x.id===w.running){
   const meta=document.createElement('small')
   meta.textContent=x.id===w.running?'ทำงานอยู่':x.paused?'พักคิว':x.count+' รอ'
   b.append(meta)
  }
  b.onclick=()=>{
   if(changingWork||sendingTask)return
   closeSmallPanel()
   if(space===x.id)return
   $('spaceList').value=x.id
   $('spaceList').dispatchEvent(new Event('change'))
  }
  return b
 }))
 if(focused)Array.from($('sideList').children).find(b=>b.dataset.spaceId===focused)?.focus({preventScroll:true})
 $('spaceList').replaceChildren(...w.spaces.map(x=>new Option(
  x.name+' · '+x.count+' รอ'+(x.paused?' · พักคิว':'')+(x.id===w.running?' · กำลังทำงาน':''),x.id,false,x.id===space)))
 $('deleteSpace').disabled=!w.saved||current.queued||current.busy
 $('memoryInfo').textContent=w.memoryCount?'ใช้บริบทจาก '+w.memoryCount+' บทสนทนาล่าสุด':'ยังไม่มีบริบทในเซสชันนี้'
 $('forgetChat').disabled=!w.memoryCount||current.busy
 $('forgetChat').title=current.busy?'รอให้งานเสร็จก่อนล้างความจำ':'เริ่มบริบทใหม่โดยเก็บประวัติแชตไว้'
 $('nextTask').placeholder=w.memoryCount?'สั่งต่อจากแชตนี้ได้เลย…':'พิมพ์คำสั่งเพื่อเพิ่มลงคิว…'
 $('pauseQueue').textContent=current.paused?'เดินคิวต่อ':'พักคิว'
 $('clearQueue').disabled=!current.count
 $('waitingTitle').textContent='งานที่รอ ('+current.count+')'
 $('runningTask').textContent=running?running.name+' • '+s.status+(s.active?' • '+s.history.filter(h=>h.action!=='handoff').length+'/40':'')+'\n'+s.task:current.paused?'พักคิวอยู่':'พร้อมรับงาน'
 $('runActions').hidden=!s.active&&!s.suspended
 $('queueReview').hidden=!s.ticket
 for(const [id,items] of [['waitingList',w.waiting],['workResults',w.results]]){
  const waiting=id==='waitingList',list=$(id)
  list.textContent=items.length?'':waiting?'ไม่มีงานรอ':'ยังไม่มีผลลัพธ์'
  items.forEach((item,i)=>{
   const article=document.createElement('article'),buttons=document.createElement('div')
   buttons.className='row'
   article.textContent=(waiting?(i+1)+'. ':new Date(item.at).toLocaleString('th-TH')+' • '+item.status+'\n')+
    item.task+(item.note?'\n'+item.note:'')
   const mode=document.createElement('small')
   mode.textContent=item.auto?'อัตโนมัติ':'ตรวจทุกขั้น'
   buttons.append(mode)
   function add(label,fn){
    const button=document.createElement('button')
    button.textContent=label;button.onclick=fn;buttons.append(button)
   }
   if(waiting){
    if(i)add('↑ เลื่อนขึ้น',()=>manageWork('up',{id:item.id}))
    add('ยกเลิก',()=>manageWork('remove',{id:item.id}))
   }else add('ใช้ซ้ำ',()=>{
    if($('nextTask').value&&!confirm('แทนที่คำสั่งที่กำลังพิมพ์หรือไม่'))return
    $('nextTask').value=item.task;$('nextAuto').checked=item.auto;modeHelp();$('nextTask').focus()
   })
   article.append(buttons);list.append(article)
  })
 }
}
let changingWork=false
async function manageWork(op,data={}){
 if(changingWork||sendingTask)return
 changingWork=true;syncDraft();$('workError').textContent=''
 try{await command('queue',{op,revision:workState.revision,...data})}finally{changingWork=false;syncDraft()}
}
async function submitWork(fromQueue){
 const field=fromQueue?$('nextTask'):task,text=field.value.trim()
 if(!text||sendingTask||changingWork)return
 sendingTask=true;syncDraft();$('addTask').disabled=true;field.readOnly=true;$('workError').textContent=''
 try{await command('start',{task:text,auto:$(fromQueue?'nextAuto':'auto').checked,request:crypto.randomUUID(),fromQueue})}
 finally{sendingTask=false;syncDraft();$('addTask').disabled=false;field.readOnly=false}
}
let chatRequest=0
const chats=$('chats'),chatBody=$('chatBody')
function chatText(tag,text,style){
 const el=document.createElement(tag)
 el.textContent=text
 if(style)el.className=style
 return el
}
async function showChats(filter,id){
 const request=++chatRequest
 $('backChats').hidden=!id
 $('backChats').onclick=()=>showChats(filter)
 $('useChat').hidden=true
 $('chatTitle').textContent=filter?'เซสชันที่พบคำสั่งนี้':'เซสชันแชต'
 chatBody.textContent='กำลังโหลด…'
 if(!chats.open)chats.showModal()
 chats.scrollTop=0
 try{
  const result=await api('chats',{task:filter,id})
  if(request!==chatRequest||!chats.open||!connected)return
  chatBody.replaceChildren()
  if(!id){
   if(!result.length)chatBody.textContent='ไม่พบคำสั่งนี้ในแชตที่บันทึกไว้บนเซิร์ฟเวอร์'
   for(const s of result){
    const card=chatText('button','','chatCard'+(s.id===space?' selected':''))
    const head=chatText('div','','row between')
    head.append(chatText('strong',s.name),chatText('span','ดูแชต ›','jump'))
    card.append(head,chatText('small',[s.id===space?'เลือกอยู่':'',s.running?'กำลังทำงาน':'',s.paused?'พักคิว':'',s.count+' รอ',s.completed+' ผลลัพธ์'].filter(Boolean).join(' · ')))
    if(s.preview)card.append(chatText('span',s.preview,'excerpt'))
    card.onclick=()=>showChats(filter,s.id)
    chatBody.append(card)
   }
   return
  }
  $('chatTitle').textContent=result.name
  const rows=[...result.results].reverse()
  if(result.current)rows.push(result.current)
  result.waiting.forEach((item,i)=>rows.push({...item,status:'รอคิวที่ '+(i+1)}))
  if(!rows.length)chatBody.textContent='ยังไม่มีคำสั่งในเซสชันนี้'
  for(const item of rows){
   const article=document.createElement('article')
   const meta=[item.at?new Date(item.at).toLocaleString('th-TH'):'',item.status,item.auto?'อัตโนมัติ':'ตรวจทุกขั้น'].filter(Boolean)
   article.append(chatText('small',meta.join(' · ')),chatText('p',item.task,'question'+(item.task===filter?' match':'')))
   if(item.note)article.append(chatText('p',item.note))
   chatBody.append(article)
  }
  $('useChat').hidden=false
  $('useChat').textContent=id===space?'เปิดคิวของเซสชันนี้':'สลับไปเซสชันนี้และเปิดคิว'
  $('useChat').onclick=async()=>{
   if(changingWork||sendingTask)return
   const previous=space
   space=id;workSignature=''
   if(!await command('state')){space=previous;return}
   if(!chats.open||request!==chatRequest)return
   if(space!==id)return showChats(filter)
   chats.close();$('drawer').hidden=true;$('openQueue').click()
  }
  const match=chatBody.querySelector('.match')
  if(match)match.scrollIntoView({block:'center'})
  else chats.scrollTop=chats.scrollHeight
 }catch(e){
  if(request===chatRequest&&chats.open)chatBody.textContent='เปิดเซสชันไม่ได้ กรุณาลองใหม่อีกครั้ง'
 }
}
$('sessionsButton').onclick=()=>showChats()
$('closeChats').onclick=()=>chats.close()
chats.onclose=()=>{
 chatRequest++;chatBody.replaceChildren()
 $('backChats').onclick=$('useChat').onclick=null
 $('chatTitle').textContent='เซสชันแชต'
}
$('openQueue').onclick=()=>{
 $('workError').textContent=''
 $('workDialog').showModal()
}
$('closeWork').onclick=()=>$('workDialog').close()
$('enqueue').onsubmit=e=>{e.preventDefault();submitWork(true)}
$('spaceList').onchange=async e=>{
 if(changingWork||sendingTask){e.target.value=space;return}
 space=e.target.value;workSignature=''
 await command('state')
}
for(const [id,op] of [['newSpace','new'],['renameSpace','rename']])$(id).onclick=()=>{
 const name=prompt('ชื่อเซสชัน (ไม่เกิน 60 ตัวอักษร)',op==='new'?'':workState.spaces.find(x=>x.id===space).name)
 if(name?.trim())manageWork(op,{name})
}
$('deleteSpace').onclick=()=>{
 const name=workState.spaces.find(s=>s.id===space).name
 if(confirm('ลบไฟล์ประวัติและความจำจากทุกเครื่องของเซสชัน “'+name+'” ถาวรหรือไม่'+(space==='main'?' ระบบจะเริ่มงานหลักใหม่แบบว่าง':'')))manageWork('delete')
}
$('clearQueue').onclick=()=>{if(confirm('ล้างทุกงานที่รอในเซสชันนี้หรือไม่'))manageWork('clear')}
$('forgetChat').onclick=()=>{
 const name=workState.spaces.find(s=>s.id===space).name
 if(confirm('ล้างความจำจากทุกเครื่องของ “'+name+'” หรือไม่ งานถัดไปจะไม่ใช้บริบทเดิม แต่ยังเปิดดูประวัติแชตได้'))manageWork('forget')
}
$('pauseQueue').onclick=()=>manageWork(workState.spaces.find(x=>x.id===space).paused?'resume':'pause')
task.setAttribute('form','prompt')
task.oninput=()=>{
 syncDraft()
 if(dock.classList.contains('mini'))return
 task.style.height='auto';task.style.height=task.scrollHeight+'px'
}
$('task').onkeydown=e=>{
 if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();if(!$('start').disabled)$('prompt').requestSubmit()}
}
let stopNotice,stopAttempt=0
$('stop').onclick=async()=>{
 const attempt=++stopAttempt,result=$('stopResult')
 clearTimeout(stopNotice)
 result.textContent='กำลังส่งคำสั่งหยุด…'
 // Emergency stop covers the running job even if the queue advanced since the last frame.
 const ok=await command('stop',{})
 if(attempt!==stopAttempt||!connected)return
 result.textContent=ok?'หยุดแล้ว · พักคิวที่มีงานรอแล้ว':'ยังยืนยันการหยุดไม่ได้ โปรดตรวจสอบและลองอีกครั้ง'
 if(ok)stopNotice=setTimeout(()=>{result.textContent=''},4000)
}
$('queueStop').onclick=()=>command('stop',{current:workState?.current??null})
function reviewPending(){
 if(!ticket)return
 approvals.close();$('settings').close();$('workDialog').close()
 closeSmallPanel();$('drawer').hidden=true;fold(false)
 $('reason').focus()
}
$('queueReview').onclick=$('reviewPending').onclick=reviewPending
function clearStepPreview(){
 $('stepPreview').hidden=true
 $('stepPreview').removeAttribute('src')
 $('previewStep').textContent='ดูรูป'
}
$('previewStep').onclick=async()=>{
 if(!$('stepPreview').hidden)return clearStepPreview()
 const id=ticket
 try{
  const r=await api('reference',{ticket})
  if(ticket!==id||$('previewStep').hidden)return
  $('stepPreview').src='data:image/png;base64,'+r.png
  $('stepPreview').hidden=false
  $('previewStep').textContent='ซ่อนรูป'
 }catch{if(ticket===id)$('previewStep').textContent='ลองใหม่'}
}
for(const button of decisions)button.onclick=async()=>{
 const mode=button.dataset.mode
 if(!ticket||approving||button.disabled||(!previewReady()&&!mode.startsWith('deny-')))return overlay()
 approving=true;overlay()
 try{await command(mode==='once'?'approve':'decision',{ticket,mode,learn:$('saveStep').checked?$('saveStep').value:''})}
 finally{approving=false;overlay()}
}
$('exit').onclick=$('signout').onclick=async()=>{
 if((active||workState?.spaces.some(s=>s.count))&&!confirm('งานและคิวร่วมจะทำต่อหลังออกจากระบบ สิทธิ์ชั่วคราวของคุณจะสิ้นสุด ต้องการออกจากระบบหรือไม่'))return
 disconnect()
 try{await api('logout')}catch{$('login').append($('error'));$('error').textContent='ตัดการเชื่อมต่อแล้ว แต่ยืนยันการยกเลิกเซสชันไม่ได้'}
}
$('viewJobs').onclick=()=>$('openQueue').click()
$('writeNow').onclick=()=>{
 if(task.disabled){$('openQueue').click();$('nextTask').focus();return}
 $('drawer').hidden=true
 fold(false)
 localStorage.setItem('deskFold','0')
 task.focus()
}
$('showLive').onclick=$('resumePreview').onclick=()=>{if(paused)$('toggle').click()}
$('toggle').onclick=()=>{
 setPaused(!paused)
 saveReconnect()
}
const taskKey='deskRecentTasks'
let storageError=false
function readTasks(){
 try{
  const items=JSON.parse(localStorage.getItem(taskKey)||'[]')
  return items.filter(t=>typeof t==='string'&&t.trim()&&t.length<=2000).slice(0,50)
 }catch{storageError=true;return []}
}
function saveTasks(items){
 try{
  if(items.length)localStorage.setItem(taskKey,JSON.stringify(items))
  else localStorage.removeItem(taskKey)
  storageError=false
 }catch{storageError=true}
}
function showTasks(){
 const items=readTasks(),list=$('taskList'),search=$('taskSearch')
 if(!items.length)search.value=''
 search.hidden=$('clearTasks').hidden=!items.length
 $('taskInfo').textContent=storageError?'บันทึกประวัติไม่ได้ ตรวจสอบพื้นที่เก็บข้อมูลของเบราว์เซอร์':
  items.length?'เก็บ 50 คำสั่งล่าสุดในเบราว์เซอร์นี้ เลือกเพื่อแก้ไขก่อนส่ง':'ยังไม่มีคำสั่งในเบราว์เซอร์นี้'
 const query=search.value.trim().toLowerCase()
 list.replaceChildren()
 for(const text of items){
  if(!text.toLowerCase().includes(query))continue
  const row=$('taskRow').content.cloneNode(true),use=row.querySelector('.reuse')
  use.disabled=task.disabled;use.title=text
  use.querySelector('span').textContent=text
  use.onclick=()=>{
   if(task.disabled||task.value.trim()&&task.value!==text&&!confirm('แทนที่ข้อความที่กำลังพิมพ์ด้วยคำสั่งนี้หรือไม่'))return
   $('drawer').hidden=true
   task.value=text;fold(false);task.focus();task.setSelectionRange(text.length,text.length)
  }
  row.querySelector('.viewSession').onclick=()=>showChats(text)
  row.querySelector('.icon').onclick=()=>{saveTasks(readTasks().filter(t=>t!==text));showTasks()}
  list.append(row)
 }
 if(items.length&&!list.childElementCount)list.textContent='ไม่พบคำสั่ง'
}
$('taskSearch').oninput=showTasks
$('clearTasks').onclick=()=>{
 if(confirm('ล้างประวัติคำสั่งทั้งหมดในเบราว์เซอร์นี้หรือไม่')){saveTasks([]);showTasks()}
}
$('history').onclick=()=>{
 $('drawer').hidden=!$('drawer').hidden
 if(!$('drawer').hidden){
  $('taskSearch').value='';showTasks();$('taskList').scrollTop=$('drawer').scrollTop=0
 }
}
$('taskHistory')?.addEventListener('click',$('history').onclick)
$('close').onclick=()=>$('drawer').hidden=true
$('more').onclick=async()=>{
 const session=client
 try{
  expanded=!expanded
  if(expanded){const rows=await api('log');if(session===client&&connected&&expanded)showLog(rows)}
  $('more').textContent=expanded?'กลับสู่รายการล่าสุด':'ดูย้อนหลัง'
 }catch(e){expanded=false;$('error').textContent=e.message}
}
function dockContrast(){
 dock.classList.toggle('light',$('theme').value!=='dark')
}
const compactPanel=matchMedia('(max-width:860px)')
function panel(open){
 $('sidePanel').hidden=!open
 $('sideToggle').setAttribute('aria-expanded',String(open))
 $('sideToggle').title=open?'ซ่อนแถบข้าง':'แสดงแถบข้าง'
 $('sideToggle').setAttribute('aria-label',$('sideToggle').title)
 dockContrast()
}
function initialPanel(){panel(!compactPanel.matches&&localStorage.getItem('deskSide')!=='0')}
function closeSmallPanel(){if(compactPanel.matches&&!$('sidePanel').hidden){panel(false);$('sideToggle').focus()}}
$('sideToggle').onclick=()=>{
 panel($('sidePanel').hidden)
 if(!compactPanel.matches)localStorage.setItem('deskSide',$('sidePanel').hidden?'0':'1')
}
$('sideShade').onclick=closeSmallPanel
$('sideNew').onclick=()=>$('newSpace').click()
compactPanel.addEventListener('change',initialPanel)
function setDetails(open){
 $('cmdDetails').hidden=!open
 $('cmdInfo').setAttribute('aria-expanded',String(open))
}
$('cmdInfo').onclick=()=>setDetails($('cmdDetails').hidden)
$('prompt').addEventListener('keydown',e=>{
 if(e.key==='Escape'&&!$('cmdDetails').hidden&&!e.isComposing){
  e.stopPropagation();setDetails(false);$('cmdInfo').focus()
 }
})
function fold(mini){
 if(mini)setDetails(false)
 if(mini!==dock.classList.contains('mini')){
  if(mini)$('sideToggle').after(dock)
  else $('drawer').before(dock)
 }
 dock.classList.toggle('mini',mini)
 syncDraft()
 if(!mini&&task.value)task.oninput()
 $('chevron').setAttribute('d',mini?'m6 15 6-6 6 6':'m6 9 6 6 6-6')
 $('fold').setAttribute('aria-expanded',String(!mini))
 label('fold',mini?'เปิดช่องคำสั่ง':'ซ่อนช่องคำสั่ง (Esc)')
 if(mini)$('chevron').setAttribute('d','M3 5h18v12H9l-5 4v-4H3zM7 9l2 2-2 2m5 0h4')
 dockContrast()
}
$('fold').onclick=()=>{
 const mini=!dock.classList.contains('mini')
 fold(mini)
 localStorage.setItem('deskFold',mini?'1':'0')
 if(!mini&&!task.disabled)task.focus()
 else $('fold').focus()
}

new ResizeObserver(overlay).observe($('picture'))

function wide(on){
 workspace.classList.toggle('wide',on)
 label('full',on?'ออกจากเต็มจอ':'เต็มจอ',on?'shrink':'expand')
 dockContrast()
}
$('full').onclick=async()=>{
 if(document.fullscreenElement)return document.exitFullscreen()
 if(workspace.classList.contains('wide'))return wide(false)
 try{await workspace.requestFullscreen()}catch{wide(true)}
}
document.onfullscreenchange=()=>wide(!!document.fullscreenElement)
const deskTools=$('deskTools')
deskTools.addEventListener('click',e=>{
 if(e.target.closest('button'))deskTools.hidePopover()
},true)
document.onkeydown=e=>{
 if(e.defaultPrevented||e.isComposing||deskTools.matches(':popover-open'))return
 if(e.key==='Escape'&&!e.shiftKey&&!e.altKey&&!e.ctrlKey&&!e.metaKey&&
    !document.querySelector('dialog[open]')&&$('drawer').hidden&&
    !(compactPanel.matches&&!$('sidePanel').hidden)&&!mine&&!ticket&&
    !dock.classList.contains('mini')&&!workspace.hidden){
  e.preventDefault()
  if(!$('cmdDetails').hidden){setDetails(false);$('cmdInfo').focus()}
  else $('fold').click()
  return
 }
 if(e.key==='Escape'){if(document.querySelector('dialog[open]'))return; if(compactPanel.matches&&!$('sidePanel').hidden)return closeSmallPanel();if(!$('drawer').hidden)$('drawer').hidden=true;else if(!document.fullscreenElement)wide(false)}}
let timer
function wake(){clearTimeout(timer);timer=setTimeout(view,0)}
async function view(){
 if(!connected||paused||document.hidden)return
 const id=epoch
 try{
  const v=await api('live',{monitor:true,frame})
  if(id!==epoch)return
  if(v.image){
   const img=new Image()
   img.src='data:image/jpeg;base64,'+v.image
   await img.decode()
   if(id!==epoch)return
   frame=v.frameKey;last=Date.now()
   screenImg.src=img.src;screenImg.hidden=false;updateManual()
   if(mine){if(keys.disabled)hint();keys.disabled=false}

   overlay()
  }
 }catch(e){
  if(id!==epoch)return
  if(e.message==='รหัสไม่ถูกต้อง')return disconnect()
 }
 if(id===epoch)timer=setTimeout(view,last?Number($('rate').value):700)
}
screenImg.onload=overlay
document.onvisibilitychange=()=>{clearView();if(!document.hidden){wake();refreshState()}}
setInterval(()=>{
 if(!connected)return
 if(last&&Date.now()-last>3000){clearView();wake()}
 syncLabel()
 if(!busy&&!document.hidden&&(mine||ticket||stream?.readyState!==1||Date.now()-lastSync>2500))refreshState()
},950)


const picture=$('picture'),keys=$('remoteKeys'),manual=$('manual')
let client=crypto.randomUUID(),mine=false,suspended=false,press,queue=[],writing=false,generation=0,moveAt=0
function ready(){
 return mine&&connected&&!paused&&!document.hidden&&last&&Date.now()-last<2200&&!screenImg.hidden
}
function hint(message){
 manual.title=mine?(message||(document.activeElement===keys?'Shift + Esc เพื่อปล่อยคีย์บอร์ด':'คลิกบนภาพเพื่อใช้เมาส์และคีย์บอร์ด')):''
}
function resetInput(){
 generation++;queue=[];press=null;keys.disabled=true;keys.value=''
 if(mine)hint('กำลังรอภาพใหม่')
}
function releaseControl(){
 if(mine){
  const previous=client
  fetch('/leave',{method:'POST',keepalive:true,headers:{'X-Qwen-UI':'1','Content-Type':'application/json'},body:JSON.stringify({client:previous})}).catch(()=>{})
  mine=false;client=crypto.randomUUID();resetInput()
  workspace.classList.remove('controlling')
  manual.title=''
 }
}
let otherControl=false,controlPending=false
function updateManual(){
 const reason=controlPending?'กำลังเปลี่ยนการควบคุม…':mine?'':otherControl?'อีกแท็บกำลังควบคุมเครื่องอยู่':paused?'เปิดภาพสดก่อนจึงจะควบคุมเองได้':!last?'รอภาพแรกก่อนจึงจะควบคุมเองได้':''
 if(manual.disabled!==!!reason)manual.disabled=!!reason
 if(!mine&&manual.title!==reason)manual.title=reason
 if($('manualReason').textContent!==reason)$('manualReason').textContent=reason
}
function syncControl(s){
 const changed=mine!==!!s.mine
 mine=!!s.mine;suspended=!!s.suspended
 otherControl=!!s.manual&&!mine
 updateManual()
 manual.textContent=mine?(suspended?'ให้ Qwen ทำต่อ':'คืนการควบคุม'):s.manual?'อีกแท็บควบคุมอยู่':'ควบคุมเอง'
 workspace.classList.toggle('controlling',mine)
 dock.classList.toggle('withTask',suspended)
 $('handoffNote').hidden=!mine||!suspended
 if(changed){
  $('handoffNote').value=''
  if(mine){closeSmallPanel();fold(suspended)}
  $('drawer').hidden=true
  clearView();wake()
  if(!mine){client=crypto.randomUUID();fold(!!s.active||localStorage.getItem('deskFold')==='1')}
 }
}
manual.onclick=async()=>{
 controlPending=true;updateManual()
 try{
 if(mine){
  resetInput()
  await command(suspended?'resume':'leave',{note:$('handoffNote').value})
 }else{
  client=crypto.randomUUID()
  await command('take')
 }
 }finally{controlPending=false;updateManual()}
}
window.addEventListener('pagehide',releaseControl)
function point(e){
 const box=picture.getBoundingClientRect()
 const w=screenImg.naturalWidth,h=screenImg.naturalHeight
 const scale=Math.min(box.width/w,box.height/h)
 const x=.5+(e.clientX-box.left-box.width/2)/(w*scale)
 const y=.5+(e.clientY-box.top-box.height/2)/(h*scale)
 if(!(x>=0&&x<=1&&y>=0&&y<=1))return null
 return {x:Math.round(x*10000),y:Math.round(y*10000)}
}
function input(data){
 if(!ready())return
 const tail=queue.at(-1)
 if(data.kind==='text'&&tail?.data.kind==='text'&&tail.data.text.length+data.text.length<=512)tail.data.text+=data.text
 else if(queue.length<40)queue.push({data,frame})
 else return hint('คำสั่งมากเกินไป โปรดตรวจหน้าจออีกครั้ง')
 pump()
}
async function pump(){
 if(writing)return
 writing=true
 try{
  while(queue.length&&ready()){
   const item=queue.shift(),g=generation
   try{await api('input',{frame:item.frame,input:item.data})}
   catch{
    if(g===generation){
     resetInput()
     hint('หน้าต่างหรือการเชื่อมต่อเปลี่ยน กรุณาคลิกบนภาพอีกครั้ง')
    }
    break
   }
  }
 }finally{writing=false;if(queue.length&&ready())pump()}
}
picture.oncontextmenu=e=>{if(mine)e.preventDefault()}
picture.onpointerdown=e=>{
 const p=point(e)
 if(!ready()||!p||![0,2].includes(e.button)||!e.isPrimary)return
 e.preventDefault();keys.focus({preventScroll:true});hint()
 press={p,id:e.pointerId,x:e.clientX,y:e.clientY,right:e.button===2}
 picture.setPointerCapture(e.pointerId)
}
picture.onpointermove=e=>{
 if(!ready()||press||e.pointerType!=='mouse'||writing||performance.now()-moveAt<75)return
 const p=point(e)
 if(p){moveAt=performance.now();input({kind:'move',...p})}
}
picture.onpointerup=e=>{
 if(!press||press.id!==e.pointerId)return
 const start=press,end=point(e)
 press=null
 if(!ready()||!end)return
 const drag=Math.hypot(e.clientX-start.x,e.clientY-start.y)>4
 input({kind:start.right?'right':drag?'drag':'click',...start.p,end})
}
picture.onlostpointercapture=()=>press=null
picture.addEventListener('wheel',e=>{
 const p=point(e)
 if(!ready()||!p||!e.deltaY)return
 e.preventDefault()
 input({kind:'wheel',...p,delta:-Math.sign(e.deltaY)*Math.min(6,Math.max(1,Math.round(Math.abs(e.deltaY)/60)))})
},{passive:false})
keys.onblur=()=>{keys.value='';hint()}
keys.onkeydown=e=>{
 if(!ready()||e.isComposing)return
 if(e.key==='Escape'&&e.shiftKey){e.preventDefault();e.stopPropagation();keys.blur();return}
 if(e.altKey||e.metaKey)return
 const ctrl=e.ctrlKey
 const key=ctrl&&/^Key[A-Z]$/.test(e.code)?e.code.slice(3):e.key
 if(/^(Backspace|Tab|Enter|Escape|PageUp|PageDown|End|Home|ArrowLeft|ArrowUp|ArrowRight|ArrowDown|Insert|Delete)$/.test(key)||ctrl&&/^[A-Z0-9]$/.test(key)){
  e.preventDefault();e.stopPropagation()
  input({kind:'key',key,ctrl,shift:e.shiftKey})
 }
}
keys.onpaste=e=>e.preventDefault()
keys.oninput=e=>{
 if(e.isComposing)return
 const text=keys.value
 keys.value=''
 if(text&&ready())input({kind:'text',text})
}
keys.oncompositionend=()=>setTimeout(()=>{if(keys.value)keys.oninput({})},0)
window.addEventListener('blur',()=>{press=null;keys.blur()})
function saveReconnect(){
 if($('remember').value!=='0')localStorage.setItem('deskReconnect',(pausedBeforeReview??paused)?'paused':'live')
 else localStorage.removeItem('deskReconnect')
}
let modelTimer,catalog,modelRequest=0
let localFolders=[],localModels=[],installRunning=false
const gb=n=>(n/1e9).toFixed(2)+' GB'
function renderModels(s){
 clearTimeout(modelTimer)
 const options=s.models.map(m=>{
  const o=new Option(m.label+(m.reason?' • '+m.reason:''),m.id)
  o.disabled=!!m.reason
  return o
 })
 if(!s.models.some(m=>m.id===s.selected))options.unshift(new Option('ไม่พบโมเดลที่เลือก',''))
 $('model').replaceChildren(...options)
 $('model').value=s.selected
 $('model').disabled=false
 $('transfer').hidden=!s.running
 installRunning=!!s.running
 $('install').disabled=installRunning
 localModels=s.models
 const folders=s.localFiles||[]
 const changed=JSON.stringify(folders)!==JSON.stringify(localFolders)
 localFolders=folders
 showLocalVariants()
 if(changed&&catalog?.models&&!$('choices').hidden){
  showFiles('weights',catalog.models,catalog.recommended,$('weights').value)
  const model=catalog.models[$('weights').selectedIndex]
  showFiles('projector',catalog.vision,model.projector,$('projector').value)
  updateSize()
 }
 $('modelStatus').textContent=s.message||''
 if(s.running){
  $('download').max=s.total
  $('download').value=s.bytes
  $('modelStatus').textContent+=' '+gb(s.bytes)+' / '+gb(s.total)
  if($('settings').open)modelTimer=setTimeout(()=>refreshModels(),1500)
 }
}
async function refreshModels(action='',data={}){
 clearTimeout(modelTimer)
 const request=++modelRequest
 if(action)$('modelError').textContent=''
 try{
  const s=await api('models'+action,data)
  if(request!==modelRequest)return
  if(s.error){
   $('modelError').textContent=s.error
   if(action)await refreshModels()
  }else renderModels(s)
 }catch(e){$('modelError').textContent=e.message}
}
const approvals=$('approvals')
let ruleSpace,ruleRequest=0,ruleRows,showHistory=false
function ruleHint(){
 const name=workState?.spaces.find(x=>x.id===space)?.name||'ที่เลือก'
 const hint=showHistory?'แสดงการอนุมัติและปฏิเสธจาก 500 เหตุการณ์ล่าสุดของเครื่อง รวมการใช้กฎเดิมและการอนุมัติครั้งเดียว':
  'แสดงกฎชั่วคราวของคุณในเซสชัน “'+name+'” และกฎถาวรที่ใช้ร่วมกันทั้งเครื่อง กฎปฏิเสธมีผลก่อนกฎอนุมัติ'
 if($('ruleHint').textContent!==hint)$('ruleHint').textContent=hint
}
function approvalHistory(events){
 // The log is newest first. Reusing a rule records two adjacent events for one decision.
 const rows=[]
 for(const [i,e] of events.entries()){
  const previous=events[i+1]
  if(e.event==='อนุมัติแล้ว'&&previous?.event==='ใช้สิทธิ์ที่จำไว้'&&previous.job===e.job&&previous.step===e.step)continue
  if(!['อนุมัติแล้ว','ใช้สิทธิ์ที่จำไว้','ไม่อนุมัติ • หาวิธีอื่น'].includes(e.event))continue
  rows.push({effect:e.event==='ไม่อนุมัติ • หาวิธีอื่น'?'deny':'allow',created:e.time,
   label:e.action+' · งาน '+e.job+' · ขั้นที่ '+e.step,reused:e.event==='ใช้สิทธิ์ที่จำไว้'})
 }
 return rows
}
function renderRules(message=''){
 const term=$('ruleSearch').value.trim().toLowerCase(),effect=$('ruleEffect').value,scope=$('ruleScope').value
 const list=showHistory?$('approvalEvents'):$('ruleList')
 const matches=ruleRows.filter(r=>(!effect||r.effect===effect)&&
  (showHistory||!scope||r.session===(scope==='session'))&&r.label.toLowerCase().includes(term))
 $('ruleStatus').textContent=message+'แสดง '+matches.length+' จาก '+ruleRows.length+' รายการ'
 list.replaceChildren(...matches.map((r,i)=>{
  const row=document.createElement('article'),info=document.createElement('div'),title=document.createElement('strong'),meta=document.createElement('small')
  row.className='row between'
  title.className=r.effect
  title.textContent=r.effect==='deny'?'ปฏิเสธ':r.reused?'อนุมัติด้วยสิทธิ์ที่จำไว้':'อนุมัติ'
  const period=r.session?'เซสชันนี้':'ถาวรทั้งเครื่อง'
  const binding=r.followsButton?'ตามปุ่ม · พิกัดที่แสดงคือตำแหน่งเดิม':
   r.effect==='allow'&&r.label.startsWith('click · ')?'เฉพาะพิกัดเดิม':''
  meta.textContent=[showHistory?'':period,binding,new Date(r.created).toLocaleString('th-TH')].filter(Boolean).join(' · ')
  info.append(title,' · '+r.label,meta)
  row.append(info)
  if(!showHistory){
   const remove=document.createElement('button')
   remove.className='remove'
   remove.textContent='ลบกฎ'
   remove.setAttribute('aria-label','ลบกฎ'+title.textContent+' '+r.label+' '+period)
   remove.onclick=()=>{
    if(space!==ruleSpace)return loadRules()
    const warning=r.effect==='deny'?'เมื่อเอากฎปฏิเสธออก ขั้นตอนนี้อาจทำงานอัตโนมัติได้อีก':'การลบมีผลกับขั้นตอนถัดไป'
    if(confirm('ลบกฎ'+title.textContent+'นี้หรือไม่\n'+r.label+'\n'+meta.textContent+'\n'+warning))loadRules(r.id,i)
   }
   row.append(remove)
  }
  return row
 }))
 if(!matches.length)list.textContent=ruleRows.length?'ไม่พบรายการที่ตรงกับตัวกรอง':showHistory?'ไม่มีประวัติการอนุมัติหรือปฏิเสธในช่วงนี้':'ยังไม่มีสิทธิ์ที่จำไว้'
}
async function loadRules(id,position){
 const request=++ruleRequest
 ruleSpace=space
 ruleHint()
 $('ruleControls').disabled=true
 $('ruleError').textContent=''
 $('ruleStatus').textContent=id?'กำลังลบกฎ…':'กำลังโหลด…'
 ruleRows=null
 $('ruleList').replaceChildren();$('approvalEvents').replaceChildren()
 try{
  const rows=await api(showHistory?'log':id?'permissions/remove':'permissions',id?{id}:{})
  if(!connected||!approvals.open||request!==ruleRequest||space!==ruleSpace)return
  ruleRows=showHistory?approvalHistory(rows):rows.reverse()
  renderRules(id?'ลบกฎแล้ว · ':'')
 }catch{
  if(request!==ruleRequest||!approvals.open)return
  $('ruleStatus').textContent=''
  $('ruleError').textContent=(id?'ยืนยันการลบกฎไม่ได้':'โหลดข้อมูลไม่ได้')+' กรุณากดโหลดใหม่เพื่อตรวจสอบรายการล่าสุด'
 }finally{
  if(request===ruleRequest){
   $('ruleControls').disabled=!ruleRows
   if(id&&approvals.open)($('ruleList').querySelectorAll('button')[position]||$('ruleReload')).focus()
  }
 }
}
function ruleView(history){
 showHistory=history
 $('savedRules').setAttribute('aria-pressed',String(!history))
 $('ruleHistory').setAttribute('aria-pressed',String(history))
 $('ruleList').hidden=$('ruleScope').hidden=history
 $('approvalEvents').hidden=!history
 $('ruleSearch').placeholder=history?'ค้นหาการกระทำหรือรหัสงาน…':'ค้นหาการกระทำหรือแอป…'
 $('ruleSearch').value=$('ruleScope').value=$('ruleEffect').value=''
 loadRules()
}
for(const link of document.querySelectorAll('.rulesLink,#rulePrefs,#sideApproved,#menuApproved'))link.onclick=()=>{
 closeSmallPanel()
 approvals.showModal()
 approvals.scrollTop=0
 ruleView(false)
}
$('closeApprovals').onclick=()=>approvals.close()
approvals.onclose=()=>{
 if(approvals.open)return
 ruleRequest++;ruleRows=ruleSpace=null
 $('ruleSearch').value=''
 for(const id of ['ruleList','approvalEvents','ruleHint','ruleStatus','ruleError'])$(id).replaceChildren()
}
$('ruleHistory').onclick=()=>ruleView(true)
$('savedRules').onclick=()=>ruleView(false)
$('ruleReload').onclick=()=>loadRules()
$('ruleSearch').oninput=$('ruleEffect').onchange=$('ruleScope').onchange=()=>renderRules()
// The previous server can serve an updated app.js before it knows about library.js.
let openLibrary=()=>{
 if(approvals.open){$('ruleError').textContent=$('libraryUnavailable').textContent;return}
 if(!$('settings').open)$('prefs').click()
 $('libraryUnavailable').hidden=false
}
for(const id of ['menuRag','sideRag','openLibrary','approvedBooks'])$(id).onclick=()=>{
 closeSmallPanel()
 openLibrary(id==='approvedBooks'?'approval':'')
}
$('prefs').onclick=()=>{
 $('settings').showModal()
 $('modelError').textContent=''
 refreshModels()
}
$('model').onchange=()=>{
 $('model').disabled=true
 refreshModels('/select',{id:$('model').value})
}
function showLocalVariants(){
 const family=$('repo').value.trim().replace(/\/$/,'').split('/').pop().replace(/[-_]gguf$/i,'').toLowerCase()
 const matches=localModels.filter(m=>family&&m.label.toLowerCase().startsWith(family))
 $('localVariants').textContent=matches.length?'ในเครื่อง • '+matches.map(m=>m.label+(m.reason?' ('+m.reason+')':'')).join(' · '):''
}
$('repo').oninput=()=>{$('choices').hidden=true;showLocalVariants()}
function fileStatus(file){
 const parts=file.parts||[file]
 const matches=parts.map(p=>({name:p.name.split('/').pop().toLowerCase(),size:p.size}))
 const folders=localFolders.filter(folder=>matches.every(p=>folder.some(f=>f.name.toLowerCase()===p.name&&f.size===p.size)))
 const similar=!folders.length&&localFolders.some(folder=>folder.some(f=>matches.some(p=>p.name===f.name.toLowerCase())))
 return {folders,label:folders.length?'✓ มีในเครื่องแล้ว':similar?'ชื่อซ้ำแต่ขนาดหรือจำนวนไฟล์ไม่ตรง':'ยังไม่มี'}
}
const gib=n=>(n/2**30).toFixed(1)+' GiB'
function showFiles(id,files,pick,value=pick){
 $(id).replaceChildren(...files.map(f=>{
  const best=f.name===pick
  const local=fileStatus(f).folders.length
  const o=new Option((local?'✓ มีแล้ว • ':'')+(best?'★ แนะนำ • ':'')+f.name+' • '+gb(f.size),f.name)
  o.classList.toggle('pick',best)
  return o
 }))
 if(value)$(id).value=value
}
function updateSize(){
 const m=catalog.models[$('weights').selectedIndex],v=catalog.vision[$('projector').selectedIndex]
 const size=m.size+v.size
 const {gpu,budget}=catalog
 for(const id of ['weights','projector']){
  const select=$(id)
  select.classList.toggle('pick',select.selectedOptions[0].classList.contains('pick'))
  select.title=select.selectedOptions[0].text
 }
 const fit=$('gpuFit')
 fit.className='warn'
 if(!gpu)fit.textContent='ตรวจไม่พบ VRAM กรุณาเลือกไฟล์เอง'
 else if(size>budget)fit.textContent='เกินงบ VRAM '+gib(size-budget)+' • อาจต้องใช้ RAM ร่วมด้วย'
 else if(!m.projector)fit.textContent='ยืนยันคู่ไฟล์ไม่ได้ โปรดตรวจชื่อรุ่นก่อนติดตั้ง'
 else if(size+gpu.total-budget>gpu.free)fit.textContent='VRAM ว่างอาจไม่พอ ควรปิดงาน GPU อื่นก่อนโหลด'
 else{
  fit.className='pick'
  fit.textContent='รวม '+gib(size)+' จากงบ '+gib(budget)+(m.projector===v.name?' • อยู่ในงบโดยประมาณ':' • ตรวจสอบรุ่น mmproj')
 }
 const weights=fileStatus(m),vision=fileStatus(v)
 for(const [id,status] of [['weightState',weights],['visionState',vision]]){
  $(id).textContent=' • '+status.label
  $(id).className=status.folders.length?'pick':'dim'
 }
 const paired=weights.folders.some(folder=>vision.folders.includes(folder)&&folder.filter(f=>/mmproj/i.test(f.name)).length===1)
 const duplicate=weights.folders.length||vision.folders.length
 $('duplicateNote').textContent=paired?'พบทั้งคู่ในโฟลเดอร์เดียวกัน เลือกโมเดลด้านบนได้เลย':duplicate?'พบไฟล์ชื่อและขนาดตรงกัน การติดตั้งจะดาวน์โหลดทั้งคู่ใหม่':'ตรวจจากชื่อและขนาดไฟล์ในเครื่อง'
 $('install').disabled=installRunning||paired
 $('install').textContent=paired?'มีชุดนี้แล้ว':(duplicate?'ดาวน์โหลดทั้งคู่ • ':'ติดตั้ง • ')+gb(size)
}
$('weights').onchange=()=>{
 const model=catalog.models[$('weights').selectedIndex]
 showFiles('projector',catalog.vision,model.projector)
 updateSize()
}
$('projector').onchange=updateSize
$('lookup').onclick=async()=>{
 $('choices').hidden=true
 $('lookup').disabled=$('repo').disabled=true
 $('lookup').textContent='กำลังค้นหา…'
 $('modelError').textContent=''
 try{
  catalog=await api('models/lookup',{repo:$('repo').value})
  if(catalog.error)throw Error(catalog.error)
  const gpu=catalog.gpu
  $('gpuInfo').textContent=gpu?gpu.name+' • '+gib(gpu.total)+' (ว่าง '+gib(gpu.free)+') • กันไว้ '+gib(gpu.total-catalog.budget)+' สำหรับบริบทและภาพ':''
  showFiles('weights',catalog.models,catalog.recommended)
  $('weights').onchange()
  $('choices').hidden=false
 }catch(e){$('modelError').textContent=e.message}
 finally{
  $('lookup').disabled=$('repo').disabled=false
  $('lookup').textContent='ดูไฟล์ในคลัง'
 }
}
$('install').onclick=()=>{
 $('install').disabled=true
 refreshModels('/install',{key:catalog.key,model:$('weights').value,mm:$('projector').value})
}
$('cancelInstall').onclick=()=>refreshModels('/cancel')
$('closePrefs').onclick=()=>$('settings').close()
for(const [id,def] of [['theme','auto'],['rate','240']]){
 const field=$(id)
 field.value=localStorage.getItem('desk.'+id)||def
 if(!field.value)field.value=def
 field.onchange=()=>{localStorage.setItem('desk.'+id,field.value);dockContrast()}
}
dockContrast()
const durationField=$('remember')
const loginDuration=$('loginDuration')
loginDuration.replaceChildren(...Array.from(durationField.options,o=>o.cloneNode(true)))
function selectedDuration(field=durationField){return field.value==='forever'?'forever':Number(field.value)}
function showDuration(duration,until){
 durationField.value=String(duration)
 loginDuration.value=durationField.value
 localStorage.setItem('desk.duration',durationField.value)
 $('expiry').textContent=duration==='forever'?'เซิร์ฟเวอร์ไม่กำหนดวันหมดอายุ หากเบราว์เซอร์ลบคุกกี้จะต้องเข้าสู่ระบบใหม่':duration?'หมดอายุ '+new Date(until).toLocaleString('th-TH',{dateStyle:'medium',timeStyle:'medium'}):'ต้องใส่รหัสใหม่เมื่อรีเฟรชหรือเปิดเว็บอีกครั้ง'
}
durationField.value=localStorage.getItem('desk.duration')||(localStorage.getItem('desk.remember')==='off'?'0':'28800')
if(!durationField.value)durationField.value='28800'
loginDuration.value=durationField.value
durationField.onchange=async()=>{
 durationField.disabled=true
 try{
  const result=await api('duration',{duration:selectedDuration()})
  if(!connected)return
  showDuration(result.duration,result.until)
  saveReconnect()
 }catch(e){
  durationField.value=localStorage.getItem('desk.duration')||'28800'
  $('expiry').textContent='บันทึกไม่ได้ กรุณาลองใหม่'
 }finally{durationField.disabled=false}
}
initialPanel()
if(durationField.value!=='0'&&localStorage.getItem('deskReconnect')){
 paused=localStorage.getItem('deskReconnect')==='paused'
 clearView()
 if(paused)label('toggle','เปิดภาพสด','play')
 command('state')
}

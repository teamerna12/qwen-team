'use strict'
{
 const dialog=$('library'),controls=$('bookControls'),status=$('bookStatus'),error=$('bookError')
 const options=['learn','photos','retrieve','visual']
 const sources={approval:'จากการอนุมัติ',atraq:'ATRAQ · Screen Map',manual:'เพิ่มเอง'}
 let data,current,request=0,preview=0
 function button(title,click,style=''){
  const b=document.createElement('button')
  b.textContent=title;b.onclick=click;b.className=style
  return b
 }
 function dirty(){
  return !$('bookDetail').hidden&&($('bookTitle').value!==(current?.title||'')||$('bookNote').value!==(current?.note||''))
 }
 function leave(){return !dirty()||confirm('ออกโดยไม่บันทึกการแก้ไขหรือไม่')}
 function notice(text=''){
  status.textContent=text;error.textContent=''
  $('retryBooks').hidden=true
 }
 function list(){
  $('bookDetail').hidden=true;$('bookList').hidden=false
  current=null
  for(const key of options)$(key).checked=data.settings[key]
  $('photos').disabled=!data.settings.learn
  $('visual').disabled=!data.settings.retrieve
  rows()
 }
 function rows(){
  const term=$('bookSearch').value.trim().toLowerCase(),filter=$('bookFilter').value,state=$('bookState').value
  const found=data.playbooks.filter(b=>(!filter||filter===b.source)&&(!state||b.enabled===(state==='enabled'))&&
   (!term||(b.title+' '+b.note).toLowerCase().includes(term)||b.steps.some(s=>stepText(s).toLowerCase().includes(term))))
  const photos=data.playbooks.reduce((sum,b)=>sum+b.steps.filter(s=>s.image).length,0)
  $('bookCount').textContent='แสดง '+found.length+' รายการ · คู่มือ '+data.playbooks.length+'/200 · รูป '+photos+'/500'
  $('bookRows').replaceChildren(...found.map((b,position)=>{
   const row=document.createElement('article'),meta=document.createElement('small')
   row.className='row'
   meta.textContent=[sources[b.source],b.steps.length?b.steps.length+' ขั้นตอน':'ข้อความ',new Date(b.updated).toLocaleDateString('th-TH')].join(' · ')
   const open=button(b.title,()=>detail(b),'plain bookName')
   open.append(meta)
   const toggle=button(b.enabled?'ใช้งานอยู่':'ปิดอยู่',()=>run({op:'toggle',id:b.id},position),b.enabled?'enabled':'')
   toggle.setAttribute('aria-pressed',String(b.enabled))
   toggle.setAttribute('aria-label','ใช้คู่มือ '+b.title)
   row.append(open,toggle)
   return row
  }))
  if(!found.length)$('bookRows').textContent=data.playbooks.length?'ไม่พบคู่มือ ลองเปลี่ยนคำค้นหาหรือตัวกรอง':'ยังไม่มีคู่มือ เพิ่มเองหรือนำเข้าจาก ATRAQ ได้'
 }
 function stepText(s){return [s.action,s.app,s.role,s.control,s.key,s.delta].filter(Boolean).join(' · ')}
 function clearPreview(){
  preview++
  $('ragMatches').replaceChildren()
  $('previewRag').disabled=false
 }
 $('ragTask').oninput=clearPreview
 $('ragForm').onsubmit=async e=>{
  e.preventDefault()
  const id=++preview,matches=$('ragMatches')
  $('previewRag').disabled=true
  matches.textContent='กำลังค้นคู่มือ…'
  try{
   const result=await api('playbooks',{op:'preview',task:$('ragTask').value})
   if(id!==preview||!dialog.open)return
   if(result.error)throw Error(result.error)
   matches.textContent=result.message||'พบ '+result.guides.length+' คู่มือ'
   for(const guide of result.guides){
    const article=document.createElement('article'),name=document.createElement('strong')
    name.textContent=guide.title
    article.append(name)
    if(guide.note)article.append('\n'+guide.note)
    for(const s of guide.steps)article.append('\n'+s.step+'. '+stepText(s)+(s.pictured?' · มีภาพตัวอย่าง':''))
    matches.append(article)
   }
  }catch(err){
   if(id===preview&&dialog.open)matches.textContent='ทดสอบไม่ได้ · '+err.message
  }finally{if(id===preview)$('previewRag').disabled=false}
 }
 function detail(book){
  notice()
  current=book
  $('bookDetail').hidden=false;$('bookList').hidden=true
  $('bookSource').textContent=book?sources[book.source]:'คู่มือใหม่'
  $('deleteBook').hidden=!book
  $('bookTitle').value=book?.title||''
  $('bookNote').value=book?.note||''
  $('bookNote').required=!book?.steps.length
  steps()
  dialog.scrollTop=0
  $('bookTitle').focus()
 }
 function steps(){
  $('bookSteps').replaceChildren(...(current?.steps||[]).map((s,i)=>{
   const row=document.createElement('article'),label=document.createElement('p')
   label.textContent=[i+1+'. '+stepText(s),s.x!=null?[s.x,s.y].join(', '):'',new Date(s.at).toLocaleString('th-TH')].filter(Boolean).join(' · ')
   row.append(label)
   if(!s.image)return row
   const img=document.createElement('img'),tools=document.createElement('div')
   tools.className='row';img.hidden=true;img.alt='ภาพก่อนทำขั้นตอนที่ '+(i+1)
   const view=button('ดูภาพ',async()=>{
    if(!img.hidden){img.hidden=true;view.textContent='ดูภาพ';return}
    view.disabled=true
    try{
     const r=await api('playbooks',{op:'photo',id:current.id,image:s.image})
     if(!row.isConnected||!dialog.open)return
     if(r.error)throw Error(r.error)
     img.src='data:image/png;base64,'+r.png
     img.hidden=false;view.textContent='ซ่อนภาพ'
    }catch(e){label.textContent='เปิดรูปไม่ได้ · '+e.message}
    finally{view.disabled=false}
   })
   const remove=button('ลบรูป',()=>{
    if(confirm('ลบรูปขั้นตอนที่ '+(i+1)+' ออกจากเครื่องถาวรและเก็บข้อความไว้หรือไม่'))run({op:'removePhoto',id:current.id,image:s.image})
   },'remove')
   tools.append(view,remove)
   row.append(tools,img)
   return row
  }))
 }
 async function run(d={},position){
  const id=++request
  clearPreview()
  controls.disabled=true
  notice('กำลังดำเนินการ…')
  try{
   const result=await api('playbooks',{...d,revision:data?.revision})
   if(id!==request||!dialog.open)return
   if(result.error)throw Error(result.error)
   data=result
   if(!d.op&&dirty()){
    const fresh=data.playbooks.find(b=>b.id===current?.id)
    if(current&&(!fresh||fresh.note!==current.note||fresh.title!==current.title)){
     current=null
     $('bookSource').textContent='สำเนาใหม่'
     $('deleteBook').hidden=true
     $('bookNote').required=true
     notice('คู่มือเดิมถูกแก้ไขหรือลบแล้ว สามารถบันทึกข้อความที่แก้ไว้เป็นคู่มือใหม่')
    }else{
     current=fresh
     notice('โหลดข้อมูลล่าสุดแล้ว ตรวจสอบก่อนบันทึก')
    }
    steps()
    return
   }
   if(d.op==='removePhoto'){
    current=data.playbooks.find(b=>b.id===d.id)
    steps()
   }else{
    if(d.op==='save')$('bookSearch').value=$('bookFilter').value=$('bookState').value=''
    list()
   }
   notice(result.message||(d.op?'บันทึกแล้ว':''))
   if(d.op!=='toggle')dialog.scrollTop=0
  }catch(e){
   if(id!==request)return
   if(data&&d.op==='settings')list()
   notice();error.textContent=e.message
   $('retryBooks').hidden=false
   dialog.scrollTop=0
  }finally{
   if(id===request){
    controls.disabled=!data
    if(position!==undefined){
     const buttons=$('bookRows').querySelectorAll('button[aria-pressed]')
     const focus=buttons[position]||buttons[buttons.length-1]||$('bookState')
     focus.focus({preventScroll:true})
    }
   }
  }
 }
 openLibrary=filter=>{
  $('libraryUnavailable').hidden=true
  dialog.showModal()
  dialog.scrollTop=0
  $('bookSearch').value=$('bookState').value='';$('bookFilter').value=filter
  run()
 }
 $('bookPending').onclick=()=>{
  if(ticket&&leave()){dialog.close();reviewPending()}
 }
 dialog.oncancel=e=>{if(!leave())e.preventDefault()}
 $('closeLibrary').onclick=()=>{if(leave())dialog.close()}
 dialog.onclose=()=>{
  if(dialog.open)return
  request++;data=current=null
  clearPreview()
  $('ragCheck').open=false
  $('ragTask').value=$('bookCount').textContent=''
  for(const key of options)$(key).checked=false
  $('bookRows').replaceChildren();$('bookSteps').replaceChildren()
  $('bookTitle').value=$('bookNote').value=$('bookSearch').value=''
  $('bookList').hidden=false;$('bookDetail').hidden=true
  notice()
 }
 for(const key of options)$(key).onchange=()=>run({op:'settings',key,value:$(key).checked})
 $('bookSearch').oninput=rows
 $('bookFilter').onchange=$('bookState').onchange=rows
 $('newBook').onclick=()=>detail(null)
 $('backBooks').onclick=()=>{if(leave()){notice();list();$('bookSearch').focus()}}
 $('reloadBooks').onclick=()=>run()
 $('retryBooks').onclick=()=>run()
 $('importAtraq').onclick=()=>run({op:'atraq'})
 $('saveBook').onclick=()=>{
  if($('bookTitle').reportValidity()&&$('bookNote').reportValidity())run({op:'save',id:current?.id,title:$('bookTitle').value,note:$('bookNote').value})
 }
 $('deleteBook').onclick=()=>{
  if(confirm('ลบคู่มือนี้และรูปทั้งหมดออกจากเครื่องถาวรหรือไม่\n'+current.title))run({op:'delete',id:current.id})
 }
 $('exportBooks').onclick=()=>{
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}))
  a.download='playbooks.json';a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
  notice('ส่งออกเฉพาะ JSON รูปต้นฉบับอยู่ใน dataset/images')
 }
}

const test=require('node:test'),assert=require('node:assert/strict')
const {decide}=require('./risk')
const {validate}=require('./planner')
const {engine}=require('./engine')
const c={app:'msedge',role:'Document',inside:true}
test('risk rules',()=>{
 for(const a of [{action:'click',x:1,y:1},{action:'type',text:'abc'},{action:'key',key:'enter'}])assert.ok(decide({...a,risk:false},c,'',true))
 const scroll={action:'scroll',delta:-3,risk:false}
 assert.equal(decide(scroll,c,'',true),'')
 for(const context of [{...c,role:'Slider'},{...c,password:true},{...c,inside:false},{...c,app:'cmd'}])assert.ok(decide(scroll,context,'',true))
 assert.ok(decide(validate({action:'key',key:'tab'}),c,'',true))
 assert.ok(decide(scroll,c,'',false))
 assert.throws(()=>validate({action:'shell'}))
 const q={action:'search',text:'โรงแรม เชียงใหม่',risk:false}
 assert.equal(decide(q,c,'ค้นหาโรงแรมในเชียงใหม่',true),'')
 assert.ok(decide({...q,text:'secret'},c,'ค้นหาโรงแรม',true))
})
const turn=()=>new Promise(r=>setImmediate(r))
test('multiply only accepts the requested factors and checks the Calculator display',async()=>{
 const task='ใช้เครื่องคิดเลขที่เปิดอยู่ คำนวณ 12 × 34'
 const action=validate({action:'multiply',text:'12*34',risk:false})
 assert.ok(decide(action,c,task,false))
 assert.ok(decide(action,c,task+' แล้วส่งผล',true))
 assert.ok(decide({...action,text:'12*35'},c,task,true))
 assert.throws(()=>validate({...action,text:'12*34;other'}))
 for(const display of ['408','409',undefined]){
  const calls=[]
  const a=engine({desktop:async d=>{calls.push(d);return {display}},plan:async()=>action,record:()=>{},delay:turn})
  a.start(task,true)
  await turn();await turn()
  assert.deepEqual(calls,[{action:'screen'},{action:'multiply',text:'12*34'}])
  assert.equal(a.state().status==='จบงาน',display==='408')
 }
})
test('calculator uses only the fixed launcher and waits for a window',async()=>{
 for(const auto of [true,false]){
  const calls=[]
  const a=engine({desktop:async d=>{calls.push(d.action);return {visible:true}},record:()=>{},delay:turn})
  a.start('เปิดเครื่องคิดเลข',auto)
  await turn()
  if(!auto){
   assert.deepEqual(calls,['screen'])
   assert.ok(a.approve(a.state().ticket))
  }
  await turn();await turn()
  assert.deepEqual(calls,['screen','calculator','calculatorVisible'])
  assert.equal(a.state().status,'จบงาน')
 }
 assert.ok(decide({action:'calculator',risk:false},c,'เปิดเครื่องคิดเลขแล้วลบไฟล์',true))
 assert.ok(decide({action:'click',risk:false},{app:'chatgpt'},'เปิดเครื่องคิดเลข',true))
})
function fixture(actions){
 const log=[],calls=[]
 const a=engine({desktop:async d=>{calls.push(d.action);return {...c,id:'1',stamp:'a',image:'test'}},plan:async()=>actions.shift(),record:(j,e)=>log.push(e),delay:turn})
 a.start('test',true)
 return {a,log,calls}
}
test('auto, ticket and no replay',async()=>{
 const {a,calls}=fixture([{action:'scroll',delta:-2,risk:false},{action:'key',key:'enter',risk:false},{action:'done'}])
 for(let i=0;i<4;i++)await turn()
 assert.ok(calls.includes('scroll'))
 assert.ok(!calls.includes('key'))
 const t=a.state().ticket
 assert.ok(t)
 assert.equal(a.approve('bad'),false)
 assert.equal(a.approve(t),true)
 assert.equal(a.approve(t),false)
 await turn();await turn()
 assert.equal(a.state().status,'จบงาน')
 assert.equal(a.state().history.length,2)
 assert.deepEqual(a.view(),{})
})
test('stop before action',async()=>{
 const {a,calls}=fixture([{action:'browser',risk:false}])
 a.stop();await turn()
 assert.equal(calls.length,0)
})
test('timeout preserves log',async()=>{
 const {a,log}=fixture([{action:'type',text:'secret'}])
 await turn()
 const t=a.state().ticket,now=Date.now
 try{Date.now=()=>now()+601000;a.tick()}finally{Date.now=now}
 assert.ok(log.includes('หมดเวลาอนุมัติ'))
 assert.equal(a.approve(t),false)
 assert.ok(!JSON.stringify(log).includes('secret'))
})
test('hotel research searches directly without blank tabs',async()=>{
 const a=await require('./planner').plan('ค้นหาโรงแรมในเชียงใหม่ 5 แห่ง เปรียบเทียบราคา คะแนนรีวิว',[])
 assert.equal(a.action,'search')
 assert.equal(a.text,'โรงแรม เชียงใหม่ ราคา คะแนนรีวิว')
})
test('read late prices and strip account header',async()=>{
 const {cleanResults,offers}=require('./research')
 const s=cleanResults(Buffer.from('account@example.com\nผลการค้นหา\nเชียงใหม่ · 22 – 23 ธ.ค.\nHotel …A\n฿1,012\nVendor\nHotel B\n฿906\nProvider').toString('base64'))
 assert.ok(!s.includes('account'))
 assert.equal(offers(s).dates.length,1)
 assert.deepEqual(offers(s).rows[1],{name:'Hotel B',price:'฿906',vendor:'Provider'})
})
test('hotel table pairs name and price, removes false success and sorts',()=>{
 const {verifyTable}=require('./research')
 const rows=[{name:'hotel A',price:'฿1,100'},{name:'hotel B',price:'฿900'}]
 const note='| 1 | Hotel A | ฿1,100 |\n| 2 | Hotel B | ฿900 |'
 assert.equal(verifyTable(note,rows,2,true),'| 1 | Hotel B | ฿900 |\n| 2 | Hotel A | ฿1,100 |')
 assert.equal(verifyTable(note.replace('900','1,100'),rows,2,true),null)
})
test('manual transfer rejects pending approvals and resumes on a new frame',async()=>{
 const {a,calls}=fixture([{action:'key',key:'enter',risk:true},{action:'done'}])
 await turn()
 const t=a.state().ticket
 assert.ok(t)
 assert.ok(a.take('one'))
 assert.equal(a.take('two'),false)
 assert.equal(a.leave('two',true),false)
 assert.equal(a.approve(t),false)
 assert.equal(a.start('replace',true),false)
 assert.ok(a.state('one').mine)
 assert.ok(a.leave('one',true))
 await turn();await turn()
 assert.equal(a.state().status,'จบงาน')
 assert.equal(calls.filter(k=>k==='screen').length,2)
 assert.equal(calls.includes('key'),false)
})
test('late plan and expired owner cannot send input or restart',async()=>{
 let respond
 const acts=[]
 const a=engine({desktop:async d=>{acts.push(d.action);return {image:'a'}},plan:()=>new Promise(ok=>respond=ok),record:()=>{},delay:turn})
 a.start('task',true);await turn()
 a.take('owner')
 respond({action:'browser',risk:false});await turn()
 const old=Date.now
 try{Date.now=()=>old()+16000;a.tick()}finally{Date.now=old}
 assert.equal(a.owns('owner'),false)
 assert.ok(a.state().suspended)
 assert.equal(a.state().active,false)
 assert.deepEqual(acts,['screen'])
})
test('manual input allows bounded gestures only',()=>{
 const {gesture}=require('./manual')
 assert.equal(gesture({kind:'key',key:'__proto__'}),undefined)
 assert.equal(gesture({kind:'click',x:1,y:10001}),undefined)
 assert.equal(gesture({kind:'search',text:'x'}),undefined)
 assert.equal(gesture({kind:'text',text:'ทดสอบ'}).text,'ทดสอบ')
 assert.equal(gesture({kind:'key',key:'A',ctrl:true}).vk,65)
})
test('same action after handoff needs new approval and keeps note',async()=>{
 const {a,calls}=fixture([{action:'browser',risk:true},{action:'browser',risk:false}])
 await turn()
 a.take('one');a.leave('one',true,'manual progress')
 await turn();await turn()
 assert.equal(a.state().history.at(-1).userUpdate,'manual progress')
 assert.ok(a.state().ticket)
 assert.equal(calls.includes('browser'),false)
})
test('remember duration is fixed and bound to client address',()=>{
 let time=100000
 const store=require('./sessions')(null,()=>time)
 const s=store.issue(null,'local',900)
 assert.equal(store.lookup(s.key,'remote'),null)
 assert.equal(store.issue(s.key,'local',-1),null)
 time+=899999
 assert.equal(store.lookup(s.key,'local').until,1000000)
 time++
 assert.equal(store.lookup(s.key,'local'),null)
 store.prune()
})
test('persistent sessions survive reload until logout and do not store credentials',t=>{
 const fs=require('node:fs'),path=require('node:path')
 const file=path.join(require('node:os').tmpdir(),require('node:crypto').randomUUID()+'.json')
 t.after(()=>fs.unlinkSync(file))
 const load=require('./sessions')
 const s=load(file).issue(null,'peer',604800)
 assert.ok(!fs.readFileSync(file,'utf8').includes(s.key))
 assert.equal(load(file).lookup(s.key,'peer').until,s.until)
 load(file).revoke(s.key)
 assert.equal(load(file).lookup(s.key,'peer'),null)
 const temp=load(file).issue(null,'peer',0)
 assert.equal(load(file).lookup(temp.key,'peer'),null)
})
test('permanent connection survives restart and time, can be shortened or revoked',t=>{
 const fs=require('node:fs'),path=require('node:path')
 const file=path.join(require('node:os').tmpdir(),require('node:crypto').randomUUID()+'.json')
 t.after(()=>{if(fs.existsSync(file))fs.unlinkSync(file)})
 let time=1000
 const load=()=>require('./sessions')(file,()=>time)
 const {key}=load().issue(null,'peer','forever')
 time+=10*365*86400000
 const store=load()
 store.prune()
 assert.equal(store.lookup(key,'peer').until,null)
 assert.equal(store.lookup(key,'other'),null)
 store.issue(key,'peer',900,true)
 time+=900000
 assert.equal(store.lookup(key,'peer'),null)
 const second=store.issue(null,'peer','forever')
 store.revoke(second.key)
 assert.equal(load().lookup(second.key,'peer'),null)
})

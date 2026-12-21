'use strict'
const test=require('node:test'),assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),os=require('node:os')
const {engine}=require('./engine')
const {permissions}=require('./permissions')
const turn=()=>new Promise(resolve=>setImmediate(resolve))
const click={action:'click',x:100,y:100,risk:false}
const target={app:'app',name:'Calculate',role:'Button',inside:true,stamp:'button1'}
const job={action:click,target,task:'private task',scope:'first'}
const verified={...job,target:{...target,elementKey:'ab'.repeat(32)}}
const moved={...verified,action:{...click,x:700,y:400},target:{...verified.target,stamp:'button2'}}
function rulesFile(t){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'desk-rules-'))
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
 return path.join(dir,'rules.json')
}
test('saved permissions survive restart, bind to exact target and task, expire and revoke',t=>{
 const file=rulesFile(t)
 let valid=true,rules=permissions(file)
 assert.equal(rules.remember(job,'allow-session','other'),false)
 assert.ok(rules.remember(job,'allow-session','first'))
 assert.ok(!fs.readFileSync(file,'utf8').includes(job.task))
 rules=permissions(file,()=>valid)
 assert.equal(rules.check(job),'allow')
 assert.equal(rules.check(verified),'allow')
 assert.equal(rules.check(moved),undefined)
 assert.equal(rules.check({...job,scope:'other'}),undefined)
 assert.equal(rules.check({...job,task:'different'}),undefined)
 assert.equal(rules.check({...job,target:{...target,stamp:'changed'}}),undefined)
 assert.equal(rules.check({...job,action:{...click,risk:true}}),undefined)
 assert.equal(rules.remove('other',rules.list('first')[0].id),false)
 valid=false
 assert.equal(rules.check(job),undefined)
 rules.prune()
 assert.deepEqual(JSON.parse(fs.readFileSync(file)),[])
 assert.ok(rules.remember(job,'deny-always'))
 rules=permissions(file)
 assert.equal(rules.check({...job,scope:'new',action:{...click,x:160}}),'deny')
 assert.equal(rules.check({...job,action:{action:'key',key:'enter'}}),'deny')
 assert.ok(rules.remove('new',rules.list('new')[0].id))
 assert.equal(rules.check(job),undefined)
})
test('verified button approval follows a move, stays private, deduplicates and can be revoked after restart',t=>{
 const file=rulesFile(t)
 let rules=permissions(file)
 assert.ok(rules.remember(verified,'allow-session',job.scope))
 rules=permissions(file)
 assert.equal(rules.check(moved),'allow')
 assert.equal(rules.check({...moved,scope:'other'}),undefined)
 assert.ok(rules.remember(moved,'allow-session',job.scope))
 const rows=rules.list(job.scope)
 assert.equal(rows.length,1)
 assert.equal(rows[0].followsButton,true)
 for(const data of [JSON.stringify(rows),fs.readFileSync(file,'utf8')]){
  for(const secret of [target.name,verified.target.elementKey,job.task])assert.ok(!data.toLowerCase().includes(secret.toLowerCase()))
 }
 assert.ok(rules.remove(job.scope,rows[0].id))
 assert.equal(permissions(file).check(verified),undefined)
})
test('verified button rules require fresh verification even at the original coordinates and stamp',()=>{
 const rules=permissions()
 assert.ok(rules.remember(verified,'allow-always'))
 // Duplicate or unidentifiable UIA controls have no verified key.
 for(const elementKey of [undefined,'cd'.repeat(32),verified.target.elementKey.toUpperCase()]){
  assert.equal(rules.check({...verified,target:{...target,elementKey}}),undefined)
 }
 for(const fields of [{app:'other'},{role:'MenuItem'},{name:'Other'},{name:'Delete'},{name:''},{role:'Unknown'},{password:true},{inside:false},{stamp:''}]){
  assert.equal(rules.check({...moved,target:{...moved.target,...fields}}),undefined)
 }
 for(const fields of [{task:'different'},{pendingKey:'handoff'},{action:{...moved.action,risk:true}}]){
  assert.equal(rules.check({...moved,...fields}),undefined)
 }
 assert.ok(rules.remember(job,'deny-session',job.scope))
 assert.equal(rules.check(moved),'deny')
 assert.equal(rules.check({...moved,scope:'other'}),'allow')
})
test('unverified keys and other roles never grant approval after a move',()=>{
 for(const fields of [{elementKey:undefined},{elementKey:'ab'.repeat(31)},{elementKey:'g'.repeat(64)},
  {elementKey:'AB'.repeat(32)},{role:'Hyperlink'},{role:'Edit'},{role:'MenuItem'}]){
  const rules=permissions()
  const original={...verified,target:{...verified.target,...fields}}
  assert.ok(rules.remember(original,'allow-always'))
  assert.equal(rules.check(original),'allow')
  assert.equal(rules.check({...moved,target:{...moved.target,...fields}}),undefined)
 }
})
test('never remember a sensitive or unknown approval',()=>{
 const rules=permissions()
 for(const fields of [{password:true},{name:'Delete'},{role:'Unknown'},{inside:false},{name:''},{stamp:''},{ambiguous:true}]){
  for(const hit of [target,verified.target])assert.equal(rules.remember({...job,target:{...hit,...fields}},'allow-always'),false)
 }
 assert.equal(rules.remember({...job,action:{action:'type',text:'private',risk:false}},'allow-always'),false)
 assert.equal(rules.remember({...verified,task:'confirm payment'},'allow-always'),false)
 assert.equal(rules.remember({...verified,action:{...click,note:'Delete'}},'allow-always'),false)
})
test('a denial replacing a moved grant cannot resurrect it when revoked',()=>{
 const rules=permissions()
 rules.remember(verified,'allow-always')
 rules.remember(moved,'deny-always')
 const rows=rules.list(job.scope)
 assert.equal(rows.length,1)
 assert.equal(rows[0].followsButton,false)
 assert.equal(rules.check(verified),'deny')
 rules.remove(job.scope,rows[0].id)
 assert.equal(rules.check(moved),undefined)
})
test('button grants require a successful, current desktop click and a valid scope',async()=>{
 for(const outcome of ['changed','expired','stopped','success']){
  let valid=true,finishClick
  const rules=permissions(null,()=>valid)
  const a=engine({rules,record:()=>{},delay:turn,plan:async(_,h)=>h.length?{action:'done'}:click,
   desktop:async d=>{
    if(d.action==='screen')return {id:'win',image:'screen'}
    if(d.action==='inspect')return {...verified.target,id:'win',name64:Buffer.from(target.name).toString('base64')}
    if(d.action==='click')return new Promise((resolve,reject)=>{
     finishClick=()=>outcome==='changed'?reject(Error('Desktop unavailable or window changed')):resolve()
    })
   }})
  a.start(job.task,true,job.scope)
  await turn()
  const pending=a.state()
  assert.ok(pending.followsButton)
  assert.ok(!JSON.stringify(pending).includes(verified.target.elementKey))
  assert.equal(a.approve(pending.ticket,'allow-session','other'),false)
  assert.ok(a.approve(pending.ticket,'allow-session',job.scope))
  assert.deepEqual(rules.list(job.scope),[])
  if(outcome==='expired')valid=false
  if(outcome==='stopped')a.stop()
  finishClick()
  await turn();await turn()
  valid=true
  assert.equal(rules.check(moved),outcome==='success'?'allow':undefined)
  if(outcome==='changed')assert.match(a.state().status,/window changed/)
 }
})
function fixture(plan){
 const calls=[],rules=permissions()
 const a=engine({rules,plan,record:()=>{},delay:turn,desktop:async d=>{
  calls.push(d.action)
  return {...target,name64:Buffer.from(target.name).toString('base64')}
 }})
 a.start(job.task,true,'first')
 return {a,calls,rules}
}
test('job denial survives handoff, blocks shifted clicks, then allows an alternative',async()=>{
 const history=[]
 const {a,calls}=fixture(async(_,h)=>{
  history.push(structuredClone(h))
  return [click,{...click,x:142},{action:'browser',risk:false},{action:'done'}][history.length-1]
 })
 await turn()
 const ticket=a.state().ticket
 assert.equal(a.approve(ticket,'bogus'),false)
 assert.ok(a.approve(ticket,'deny-once'))
 assert.equal(a.approve(ticket),false)
 assert.ok(a.take('owner'))
 assert.ok(a.leave('owner',true))
 for(let i=0;i<6;i++)await turn()
 assert.equal(history[1][0].action,'denied')
 assert.ok(!calls.includes('click'))
 assert.ok(calls.includes('browser'))
 assert.equal(a.state().status,'จบงาน')
})
test('session denial applies before automatic execution, stops a loop and isolates sessions',async()=>{
 const {a,calls}=fixture(async()=>click)
 await turn()
 const ticket=a.state().ticket
 assert.ok(!a.approve(ticket,'deny-session','other'))
 assert.ok(a.approve(ticket,'deny-session','first'))
 for(let i=0;i<7;i++)await turn()
 assert.equal(a.state().active,false)
 assert.equal(a.state().history.length,5)
 assert.ok(!calls.includes('click'))
 a.start(job.task,true,'other')
 await turn()
 assert.ok(a.state().ticket)
})
test('permanent approval reuses exact verified action and session denial overrides it',async()=>{
 const {a,calls,rules}=fixture(async(_,h)=>h.length?{action:'done'}:click)
 await turn()
 assert.ok(a.approve(a.state().ticket,'allow-always','first'))
 await turn();await turn()
 assert.equal(a.state().status,'จบงาน')
 assert.ok(a.start(job.task,true,'other'))
 await turn();await turn()
 assert.equal(calls.filter(x=>x==='click').length,2)
 rules.remember(job,'deny-session','first')
 assert.equal(rules.check(job),'deny')
})

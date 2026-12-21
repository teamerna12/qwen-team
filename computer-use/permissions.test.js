'use strict'
const test=require('node:test'),assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),os=require('node:os')
const {engine}=require('./engine')
const {permissions}=require('./permissions')
const turn=()=>new Promise(resolve=>setImmediate(resolve))
const click={action:'click',x:100,y:100,risk:false}
const target={app:'app',name:'Calculate',role:'Button',inside:true,stamp:'button1'}
const job={action:click,target,task:'private task',scope:'first'}
test('saved permissions survive restart, bind to exact target and task, expire and revoke',t=>{
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'desk-rules-'))
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
 const file=path.join(dir,'rules.json')
 let valid=true,rules=permissions(file)
 assert.equal(rules.remember(job,'allow-session','other'),false)
 assert.ok(rules.remember(job,'allow-session','first'))
 assert.ok(!fs.readFileSync(file,'utf8').includes(job.task))
 rules=permissions(file,()=>valid)
 assert.equal(rules.check(job),'allow')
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
test('never remember a sensitive or unknown approval',()=>{
 const rules=permissions()
 for(const fields of [{password:true},{name:'Delete'},{role:'Unknown'},{inside:false},{name:''}]){
  assert.equal(rules.remember({...job,target:{...target,...fields}},'allow-always'),false)
 }
 assert.equal(rules.remember({...job,action:{action:'type',text:'private',risk:false}},'allow-always'),false)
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

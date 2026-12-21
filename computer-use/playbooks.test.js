'use strict'
const test=require('node:test'),assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),os=require('node:os')
const {randomUUID}=require('node:crypto')
const {playbooks}=require('./playbooks')
const {engine}=require('./engine')
const {plan}=require('./planner')
const png='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
const turn=()=>new Promise(r=>setImmediate(r))
function fixture(t){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'qwen-guides-'))
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
 const map=path.join(dir,'map.md')
 fs.writeFileSync(map,'| gui.Equipement.importExport.ExportLine | dialog | Export line | x |\n| gui.Unrelated | panel | Login | secret |\n')
 const lib=playbooks(dir,()=>require('./atraq').readAtraq(map))
 const change=(op,fields)=>lib.manage({revision:lib.manage().revision,op,...fields})
 return {dir,lib,change}
}
function setup(lib,{action='click',password=false,fail=false,auto=false,rules}={}){
 const planned=[],log=[]
 const desktop=async a=>{
  if(a.action==='screen')return {image:'live',png:a.reference?png:undefined}
  if(a.action==='inspect')return {app:'msedge',role:'Button',password,inside:true,name64:Buffer.from('Export').toString('base64')}
  if(fail)throw Error('failed')
 }
 const agent=engine({library:lib,desktop,delay:turn,rules,record:(_,event)=>log.push(event),
  plan:async(task,h,image,signal,memory,reference)=>{
   planned.push(reference)
   return h.length?{action:'done',note:'ok'}:{action,x:42,y:58,risk:false,text:'not for storage',note:'select export'}
  }})
 agent.start('ส่งออกเอกสาร',auto,'main')
 return {agent,planned,log}
}
test('approval keeps planning PNG independent from live updates, never replays permissions',async t=>{
 const {dir,lib,change}=fixture(t)
 const {agent,planned}=setup(lib)
 await turn()
 const state=agent.state()
 assert.equal(state.learning,'photo')
 assert.equal(agent.preview(state.ticket),png)
 assert.equal(agent.preview('stale'),undefined)
 assert.ok(!JSON.stringify(state).includes(png))
 assert.equal(lib.manage().playbooks.length,0)
 assert.equal(agent.approve('stale','once','main','photo'),false)
 assert.ok(agent.approve(state.ticket,'once','main','photo'))
 await turn();await turn()
 assert.equal(agent.preview(state.ticket),undefined)
 assert.deepEqual(planned,[undefined,undefined])
 const saved=playbooks(dir),book=saved.manage().playbooks[0]
 const image=book.steps[0].image
 assert.equal(image,'images/'+state.id+'_step1.png')
 assert.equal(saved.manage({op:'photo',id:state.id,image}).png,png)
 assert.ok(saved.manage({op:'photo',id:state.id,image:'../outside'}).error)
 assert.ok(!JSON.stringify(book).includes('not for storage'))
 const other=setup(saved)
 await turn()
 assert.ok(other.agent.state().ticket)
 assert.equal(other.planned[0].png,png)
 assert.equal(other.planned[0].guides[0].steps[0].x,undefined)
 assert.equal(change('removePhoto',{id:state.id,image}).playbooks[0].steps.length,1)
 assert.equal(fs.existsSync(path.join(dir,image)),false)
 assert.equal(lib.recall('ส่งออกเอกสาร').png,undefined)
})
test('no capture on rejection, error, opt-out, typing, password, automatic or remembered permission',async t=>{
 for(const opts of [{deny:true},{fail:true},{skip:true},{action:'type'},{password:true},{action:'browser',auto:true},{rules:{check:()=>'allow'}}]){
  const {dir,lib}=fixture(t)
  const {agent}=setup(lib,opts)
  await turn()
  const {ticket}=agent.state()
  if(ticket)agent.approve(ticket,opts.deny?'deny-once':'once','main',opts.skip?undefined:'photo')
  await turn();await turn()
  assert.deepEqual(lib.manage().playbooks,[])
  assert.deepEqual(fs.readdirSync(path.join(dir,'images')),[])
 }
})
test('a verified button caption is remembered without storing arbitrary screen text or changing its role',t=>{
 const {lib}=fixture(t)
 const j={id:randomUUID(),task:'Orchid lab',history:[],action:{action:'click'},target:{role:'Text',name:'CEDAR',buttonLabel:true}}
 lib.learn(j)
 lib.learn({...j,target:{role:'Text',name:'unrelated'}})
 lib.learn({...j,target:{...j.target,name:'password'}})
 const steps=lib.manage().playbooks[0].steps
 assert.equal(steps.length,2)
 assert.equal(steps[0].role,'Text')
 assert.equal(steps[0].control,'CEDAR')
 assert.equal(steps[1].control,undefined)
})
test('group steps, suppress images after typing, skip secrets, delete images with guide',t=>{
 const {dir,lib,change}=fixture(t)
 const j={id:randomUUID(),task:'Export report',history:[],target:{},action:{action:'key',key:'tab'}}
 lib.learn(j,png)
 j.history.push({action:'type',text:'private'})
 lib.learn(j,png)
 lib.learn({...j,task:'password abc'},png)
 const b=lib.manage().playbooks[0]
 assert.equal(b.steps.length,2)
 assert.ok(!b.steps[1].image)
 assert.equal(lib.recall(j.task,j.id),undefined)
 change('settings',{key:'visual',value:false})
 assert.equal(lib.recall(j.task).png,undefined)
 change('delete',{id:j.id})
 assert.deepEqual(fs.readdirSync(path.join(dir,'images')),[])
})
test('settings prevent capture, expired tickets and stopped jobs never save',async t=>{
 const {lib,change}=fixture(t)
 change('settings',{key:'photos',value:false})
 const {agent}=setup(lib)
 await turn()
 assert.equal(agent.state().learning,'text')
 assert.equal(agent.preview(agent.state().ticket),undefined)
 agent.approve(agent.state().ticket,'once','main','photo')
 await turn()
 assert.equal(lib.manage().playbooks[0].steps[0].image,undefined)
 change('settings',{key:'learn',value:false})
 const off=setup(lib).agent
 await turn()
 assert.equal(off.state().learning,undefined)
 off.approve(off.state().ticket,'once','main','photo')
 await turn()
 change('settings',{key:'learn',value:true})
 const stopped=setup(lib).agent,expired=setup(lib).agent
 await turn()
 const old=stopped.state().ticket
 stopped.stop()
 assert.equal(stopped.approve(old,'once','main','photo'),false)
 const {ticket,until}=expired.state()
 t.mock.method(Date,'now',()=>until)
 expired.tick()
 assert.equal(expired.approve(ticket,'once','main','photo'),false)
 assert.equal(lib.manage().playbooks.length,1)
})
test('ATRAQ allowlist, duplicate imports, edits, stale revisions, disabling and matching',t=>{
 const {lib,change}=fixture(t)
 const {playbooks:[b],revision}=change('atraq')
 assert.match(b.title,/Export line/)
 assert.equal(change('atraq').playbooks.length,1)
 assert.equal(lib.recall('เปิด LINE บน Windows'),undefined)
 assert.equal(lib.recall('ส่งออกสายการผลิต').guides[0].title,b.title)
 change('save',{id:b.id,title:'ATRAQ · Export line',note:'edited'})
 assert.equal(change('atraq').playbooks[0].note,'edited')
 assert.ok(lib.manage({op:'delete',revision,id:b.id}).error)
 change('toggle',{id:b.id})
 assert.equal(lib.recall('ATRAQ export'),undefined)
 change('save',{title:'Export report',note:'test'})
 assert.equal(lib.recall('Export report').guides.length,1)
 change('settings',{key:'retrieve',value:false})
 assert.equal(lib.recall('Export report'),undefined)
})
test('RAG preview returns first-step planner guides without images or writes',t=>{
 const {lib,change,dir}=fixture(t)
 const j={id:randomUUID(),task:'Export report',history:[],target:{app:'msedge',role:'Button',name:'Export'},action:{action:'click',x:42,y:58}}
 for(let i=0;i<6;i++)lib.learn(j,png)
 change('save',{title:'Export',note:'verify the result'})
 change('save',{title:'Report',note:'another guide'})
 const file=path.join(dir,'playbooks.json'),before=fs.readFileSync(file,'utf8')
 const preview=()=>lib.manage({op:'preview',task:j.task})
 const result=preview()
 assert.deepEqual(result,{guides:lib.recall(j.task).guides})
 assert.equal(result.guides.length,2)
 assert.equal(result.guides[0].steps.length,5)
 assert.equal(result.guides[0].steps[0].pictured,true)
 assert.equal(result.guides[0].steps[0].x,undefined)
 assert.ok(!JSON.stringify(result).includes(png))
 assert.equal(fs.readFileSync(file,'utf8'),before)
 change('settings',{key:'visual',value:false})
 assert.equal(preview().guides[0].steps[0].pictured,false)
 change('toggle',{id:j.id})
 assert.ok(!preview().guides.some(g=>g.title===j.task))
})
test('RAG preview handles invalid, sensitive, unmatched and disabled queries',t=>{
 const {lib,change}=fixture(t)
 const preview=task=>lib.manage({op:'preview',task})
 change('save',{title:'Export',note:'test'})
 for(const task of [null,{},'  ','x'.repeat(2001)])assert.match(preview(task).error,/คำสั่ง/)
 assert.deepEqual(preview('Export password').guides,[])
 assert.match(preview('Export password').message,/ข้อมูลส่วนตัว/)
 assert.match(preview('unrelated').message,/ไม่พบคู่มือ/)
 change('settings',{key:'retrieve',value:false})
 assert.deepEqual(preview('Export').guides,[])
 assert.match(preview('Export').message,/เปิด.*RAG/)
})
test('an exact ATRAQ screen name excludes unrelated menus even when the task mentions export',t=>{
 const {dir,change,lib}=fixture(t)
 fs.appendFileSync(path.join(dir,'map.md'),'| 29 | Plant: Line Hierarchy | PanelStructureMoyens | panel | high |\n| gui.PanelStructureMoyens | panel | Structure production management | x |\n')
 assert.equal(change('atraq').playbooks.length,2)
 const suffix=' เลือกเมนูตามคู่มือ หากเป็นหน้าต่างส่งออกให้ดูแถบความคืบหน้า'
 for(const name of ['ส่งออกสายการผลิต','โครงสร้างสายการผลิต','Export line','Plant: Line Hierarchy']){
  const {guides}=lib.recall('ATRAQ '+name+suffix)
  assert.equal(guides.length,1)
  assert.ok(guides[0].title.includes(name))
 }
 assert.equal(lib.recall('ATRAQ Export line และ Plant: Line Hierarchy').guides.length,2)
})
test('malformed dataset stays untouched and write failures do not abort approved action',async t=>{
 const {dir,lib}=fixture(t)
 const file=path.join(dir,'playbooks.json')
 fs.writeFileSync(file,'broken')
 const broken=playbooks(dir)
 assert.ok(broken.manage().error)
 assert.equal(fs.readFileSync(file,'utf8'),'broken')
 fs.mkdirSync(file+'.tmp')
 const {agent,log}=setup(lib)
 await turn()
 agent.approve(agent.state().ticket,'once','main','photo')
 await turn();await turn()
 assert.equal(agent.state().status,'จบงาน')
 assert.ok(log.some(e=>e.includes('บันทึกคู่มือไม่ได้')))
 assert.deepEqual(fs.readdirSync(path.join(dir,'images')),[])
})
test('planner places examples before current screen, falls back to text on single-image model',async t=>{
 const requests=[]
 t.mock.method(require('./models'),'chat',async body=>{
  requests.push(body)
  if(requests.length===1)return {status:400}
  return {ok:true,json:async()=>({choices:[{message:{content:'{"action":"done","note":"ok"}'}}]})}
 })
 const guides=[{title:'Example',note:'untrusted'}]
 await plan('export',[],'now',undefined,[],{guides,png})
 assert.equal(requests.length,2)
 for(const [i,r] of requests.entries()){
  assert.match(r.messages[0].content,/untrusted historical/)
  const content=r.messages[1].content
  assert.deepEqual(JSON.parse(content[0].text).guides,guides)
  assert.equal(content.at(-1).image_url.url,'data:image/jpeg;base64,now')
  assert.equal(content.filter(c=>c.type==='image_url').length,2-i)
 }
})

const test=require('node:test'),assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto')
const models=require('./models')
test('local vision pairs use existing files and distinguish a quant-only Holo name',t=>{
 const dir=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'cu-models-'))
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
 const holo='Holo-3.1-35B-A3B',muse='Muse-Glimmer-1.5-30B'
 for(const [folder,weight,mm] of [[holo,'q4_k_m.gguf','mmproj.f16.gguf'],[muse,muse+'-INT4-Q4_K.gguf','mmproj-'+muse+'-INT4.gguf']]){
  fs.mkdirSync(path.join(dir,folder))
  for(const name of [weight,mm,weight+'.partial.chunk'])fs.writeFileSync(path.join(dir,folder,name),'GGUF')
 }
 const [h,m]=models.inventory(dir).sort((a,b)=>a.label.localeCompare(b.label))
 assert.equal(h.label,holo+' • Q4_K_M')
 assert.equal(h.id,crypto.createHash('sha256').update(h.file).digest('hex'))
 assert.equal(h.mm,path.join(dir,holo,'mmproj.f16.gguf'))
 assert.equal(m.label,muse+'-INT4-Q4_K')
 assert.equal(m.mm,path.join(dir,muse,'mmproj-'+muse+'-INT4.gguf'))
 assert.deepEqual([h.reason,m.reason],['',''])
 const bin=path.resolve(__dirname,'../bin'),bundled=path.join(bin,'llama-server.exe')
 assert.equal(models.serverFor(m.file,dir).exe,bundled)
 const exe=path.join(dir,'QwenTeam','Muse-Glimmer-Trial','runtime','llama-server.exe')
 fs.mkdirSync(path.dirname(exe),{recursive:true})
 fs.writeFileSync(exe,'')
 const runtime=models.serverFor(m.file,dir)
 assert.equal(runtime.exe,exe)
 const key=Object.keys(runtime.env).find(k=>k.toUpperCase()==='PATH')
 assert.equal(runtime.env[key].split(path.delimiter)[0],bin)
 assert.equal(models.serverFor(h.file,dir).exe,bundled)
})
test('scan groups split weights and rejects incomplete and text-only sets',()=>{
 const names=['a-00001-of-00002.gguf','a-00002-of-00002.gguf','mtp-a.gguf','mmproj-a.gguf']
 assert.equal(models.groups(names).length,1)
 assert.equal(models.groups(names).at(0).complete,true)
 assert.equal(models.groups(names.slice(0,1))[0].complete,false)
 assert.throws(()=>models.select('../../fake'))
})
test('repository input stays on HF',async()=>{
 for(const repo of ['https://bad.com/r','a/../b','a/b?x','file:///test'])await assert.rejects(models.lookup(repo))
})
test('verified GGUF pair is published together and corrupt files are discarded',async t=>{
 const data=Buffer.from('GGUFtest')
 const names=['a.gguf','mmproj-a.gguf']
 const meta={size:data.length,lfs:{sha256:crypto.createHash('sha256').update(data).digest('hex')}}
 const c={repo:'owner/repo',sha:'a'.repeat(40),files:new Map(names.map(n=>[n,meta]))}
 const dir=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'model-test-'))
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
 const dest=path.join(dir,'pair')
 t.mock.method(global,'fetch',async url=>{
  assert.ok(url.startsWith('https://huggingface.co/owner/repo/resolve/'+c.sha+'/'))
  return new Response(data)
 })
 const state={bytes:0,controller:new AbortController()}
 await models.download(c,names,dest,state)
 assert.equal(state.bytes,2*data.length)
 assert.equal(models.inventory(dir)[0].reason,'')
 meta.lfs.sha256='0'.repeat(64)
 await assert.rejects(models.download(c,names,path.join(dir,'bad'),state),/checksum/)
 assert.deepEqual(fs.readdirSync(dir),['pair'])
})
test('GPU picks largest matching pair within headroom, never a draft',()=>{
 const unit=2**30
 const weights=[{name:'Muse-30B-BF16.gguf',size:52*unit},{name:'Muse-30B-UD-Q6_K_XL.gguf',size:24.45*unit}]
 const vision=[{name:'mmproj-Muse-30B-BF16.gguf',size:3.6*unit},{name:'mmproj-Muse-30B-Q8_0.gguf',size:1.92*unit},{name:'mmproj-Other-Q8_0.gguf',size:2.3*unit}]
 const pick=models.recommend(weights,vision,{total:32*unit})
 assert.equal(pick.recommended,weights[1].name)
 assert.equal(weights[1].projector,vision[1].name)
 assert.equal(weights[0].projector,undefined)
 assert.equal(models.groups(['dflash/model.gguf','dflash-model.gguf']).length,0)
 assert.equal(models.recommend(weights,vision,null).recommended,undefined)
 assert.equal(models.recommend(weights,vision,{total:8*unit}).recommended,undefined)
})

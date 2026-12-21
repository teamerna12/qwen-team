const test=require('node:test'),assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto')
const models=require('./models')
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
 const dir=fs.mkdtempSync(path.resolve(__dirname,'private/model-test-'))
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

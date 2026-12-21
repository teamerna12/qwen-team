'use strict'
const fs=require('node:fs'),path=require('node:path')
const {createHash}=require('node:crypto')

function writeJson(file,value){
 fs.writeFileSync(file+'.tmp',JSON.stringify(value,null,2)+'\n',{mode:0o600})
 fs.renameSync(file+'.tmp',file)
}

// Older profile directories can each contain a main.json. Give every such
// path a stable public ID and leave the original file in place.
const hash=value=>createHash('sha256').update(value).digest('hex')
function legacyId(folder,id){
 const hex=hash(folder+'/'+id).slice(0,32)
 return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-')
}
function chatStore(file,conversation){
 const root=path.join(path.dirname(file),'chats')
 fs.mkdirSync(root,{recursive:true,mode:0o700})
 const cache=new Map()
 const validId=/^(main|[a-f0-9-]{36})$/
 function list(){
  const seen=new Set(),rows=[]
  function scan(dir,folder){
   for(const entry of fs.readdirSync(dir,{withFileTypes:true})){
    const target=path.join(dir,entry.name)
    if(!folder&&entry.isDirectory()&&/^[a-f0-9]{64}$/.test(entry.name)){
     scan(target,entry.name)
     continue
    }
    if(!entry.isFile()||!entry.name.endsWith('.json'))continue
    const original=entry.name.slice(0,-5)
    if(!validId.test(original))continue
    const id=folder?legacyId(folder,original):original
    if(seen.has(id))throw Error('Duplicate chat id')
    seen.add(id)
    const stat=fs.statSync(target,{bigint:true})
    const stamp=[stat.ino,stat.size,stat.mtimeNs,stat.ctimeNs].join('/')
    if(cache.get(id)?.stamp!==stamp){
     try{
      const r=JSON.parse(fs.readFileSync(target,'utf8').replace(/^\uFEFF/,''))
      if(r.id!==original||typeof r.name!=='string'||!Array.isArray(r.history)||
         !r.history.every(h=>h&&typeof h.task==='string'&&(h.note==null||typeof h.note==='string')))throw Error('Invalid chat')
      cache.set(id,{target,original,stamp,chat:{id,name:r.name,results:r.history}})
     }catch{
      console.error('Cannot read chat',id)
      cache.set(id,{target,original,stamp})
     }
    }
    const {chat}=cache.get(id)
    if(chat)rows.push(chat)
   }
  }
  scan(root)
  for(const id of cache.keys())if(!seen.has(id))cache.delete(id)
  return rows.sort((a,b)=>a.id==='main'?-1:b.id==='main'?1:0)
 }
 function save(s){
  if(!validId.test(s.id))throw Error('Invalid chat id')
  const entry=cache.get(s.id)
  const target=entry?.target||path.join(root,s.id+'.json')
  if(entry?!entry.chat:fs.existsSync(target))throw Error('Chat unavailable')
  writeJson(target,{version:1,id:entry?.original||s.id,name:s.name,updatedAt:Date.now(),
   memory:conversation(s.results),history:s.results})
  cache.set(s.id,{target,original:entry?.original||s.id,chat:s})
 }
 function remove(id){
  const entry=cache.get(id)
  if(!entry?.chat)throw Error('Unknown chat')
  fs.unlinkSync(entry.target)
  cache.delete(id)
 }
 return {list,save,remove,previous:(profile,id)=>legacyId(hash(profile),id)}
}
module.exports={chatStore,writeJson}

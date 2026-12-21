'use strict'
const crypto=require('node:crypto')
const fs=require('node:fs')
const durations=new Set([0,900,3600,28800,86400,604800,2592000,'forever'])
const permanent=s=>s.duration==='forever'&&s.until===null
const digest=value=>crypto.createHash('sha256').update(value||'').digest('hex')
module.exports=function sessions(file,now=Date.now){
 const entries=new Map(file&&fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):[])
 function save(){
  if(!file)return
  fs.writeFileSync(file+'.tmp',JSON.stringify([...entries].filter(([,s])=>s.duration>0||permanent(s))))
  fs.renameSync(file+'.tmp',file)
 }
 function prune(){
  const before=entries.size
  for(const [id,s] of entries)if(!permanent(s)&&s.until<=now())entries.delete(id)
  if(entries.size!==before)save()
 }
 prune()
 return {
  prune,
  validDigest(id){
   const s=entries.get(id)
   return !!s&&(permanent(s)||s.until>now())
  },
  lookup(key,address){
   const s=entries.get(digest(key))
   return s&&s.address===address&&(permanent(s)||s.until>now())?s:null
  },
  issue(old,address,duration,renew=false){
   if(!durations.has(duration))return null
   const key=renew?old:crypto.randomBytes(32).toString('base64url')
   const until=duration==='forever'?null:now()+(duration||28800)*1000
   entries.delete(digest(old))
   entries.set(digest(key),{address,until,duration})
   save()
   return {key,until}
  },
  revoke(key){if(entries.delete(digest(key)))save()}
 }
}

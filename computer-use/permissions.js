'use strict'
const fs=require('node:fs')
const {createHash,randomUUID}=require('node:crypto')
const {sensitive,decide}=require('./risk')
const digest=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex')

function identity(j){
 const a=j.action,c=j.target
 const tool=['calculator','multiply','browser','search'].includes(a.action)
 const named=c.name?.trim().toLowerCase()
 const point=a.action==='click'?[a.x,a.y]:null
 const button=(named||c.controlKey)&&['Button','Hyperlink','MenuItem','TabItem','CheckBox','RadioButton'].includes(c.role)
 const context=tool?[]:[c.app,c.role,named||c.controlKey,c.href64]
 // A refusal follows a named button even if the proposed click moves within it.
 const activate=button&&(a.action==='click'||a.action==='key'&&a.key==='enter')
 const target=digest([activate?'activate':a.action,...context,activate?null:a.key,a.delta,a.text])
 const location=button?null:point
 const exact=digest([target,a.action,j.task.trim(),point,tool?null:c.stamp])
 const safeTool=tool&&!decide(a,c,j.task,true)
 const buttonClick=a.action==='click'&&c.role==='Button'
 const knownControl=c.inside&&c.stamp&&named&&c.role&&c.role!=='Unknown'&&!c.ambiguous&&
  !(buttonClick&&(sensitive.test(j.task)||sensitive.test(a.note||'')))&&
  !c.password&&!sensitive.test(named)&&a.action!=='type'&&
  (a.action!=='click'||button||c.role==='Edit')&&
  (a.action!=='key'||['tab','up','down','left','right','ctrl+t','ctrl+l'].includes(a.key))
 const remember=a.risk===false&&!j.pendingKey&&(safeTool||!tool&&!!knownControl)
 // elementKey is supplied by the desktop's UIA inspection, never the planner or a guide.
 // controlKey alone is not evidence of identity: it can be derived from a rectangle.
 const element=remember&&buttonClick&&c.app&&
  typeof c.elementKey==='string'&&/^[a-f0-9]{64}$/.test(c.elementKey)
  ?digest(['button-v1',target,j.task.trim(),c.elementKey]):undefined
 const label=[a.action,a.key,a.delta,...(tool?[]:[c.app,c.role]),point?.join(', ')].filter(Boolean).join(' · ')
 return {target,location,exact,remember,label,element}
}
function permissions(file,valid=()=>true){
 let rows=file&&fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):[]
 if(!Array.isArray(rows)||rows.some(r=>!r||!['allow','deny'].includes(r.effect)||!r.target||!r.exact||!(r.scope===null||typeof r.scope==='string')))throw Error('Invalid permissions file')
 function commit(next){
  if(file){
   fs.writeFileSync(file+'.tmp',JSON.stringify(next,null,2)+'\n',{mode:0o600})
   fs.renameSync(file+'.tmp',file)
  }
  rows=next
 }
 if(file&&!fs.existsSync(file))commit([])
 function prune(){
  const next=rows.filter(r=>r.scope===null||valid(r.scope))
  if(next.length!==rows.length)commit(next)
 }
 function visible(scope){return rows.filter(r=>r.scope===null||r.scope===scope&&valid(scope))}
 function matches(r,key){
  if(r.target!==key.target)return false
  // Existing grants stay point-bound. Never fall back to a point for an element grant.
  if(r.effect==='allow')return r.element===undefined?r.exact===key.exact:!!key.element&&r.element===key.element
  return !r.location||!!key.location&&key.location.every((v,i)=>Math.abs(v-r.location[i])<=15)
 }
 function canRemember(j,mode,scope,key=identity(j)){
  if(!['allow-session','deny-session','allow-always','deny-always'].includes(mode))return false
  if(mode.endsWith('-session')&&(!scope||scope!==j.scope||!valid(scope)))return false
  return mode.startsWith('deny-')||key.remember
 }
 return {
  prune,canRemember,
  forgetSpace(id){
   const next=rows.filter(r=>r.scope===null||(r.scope.split(':')[1]||'main')!==id)
   if(next.length!==rows.length)commit(next)
  },
  check(j){
   const key=identity(j),rules=visible(j.scope).filter(r=>matches(r,key))
   if(rules.some(r=>r.effect==='deny'))return 'deny'
   if(key.remember&&rules.length)return 'allow'
  },
  remember(j,mode,scope){
   const key=identity(j)
   if(!canRemember(j,mode,scope,key))return false
   const [effect,period]=mode.split('-')
   const rule={id:randomUUID(),scope:period==='session'?scope:null,effect,created:Date.now(),...key}
   if(effect==='deny')delete rule.element
   const next=rows.filter(r=>r.scope!==rule.scope||!matches(r,key))
   commit([...next,rule])
   return true
  },
  list(scope){
   return visible(scope).map(({id,effect,created,label,scope,element})=>({
    id,effect,created,label,session:!!scope,followsButton:!!element
   }))
  },
  remove(scope,id){
   if(!visible(scope).some(r=>r.id===id))return false
   commit(rows.filter(r=>r.id!==id))
   return true
  }
 }
}
module.exports={permissions,identity}

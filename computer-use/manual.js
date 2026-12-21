'use strict'
// Convert only explicitly supported user gestures. Never forward raw request fields.
const keys=new Map(Object.entries({
 Backspace:8,Tab:9,Enter:13,Escape:27,PageUp:33,PageDown:34,End:35,Home:36,
 ArrowLeft:37,ArrowUp:38,ArrowRight:39,ArrowDown:40,Insert:45,Delete:46
}))
function gesture(d){
 const bounded=(n,max)=>Number.isInteger(n)&&n>=0&&n<=max
 const point=p=>p&&bounded(p.x,10000)&&bounded(p.y,10000)
 if(!d)return
 const {kind,x,y}=d
 if(kind==='text'&&typeof d.text==='string'&&d.text.length&&d.text.length<=512&&!/[\x00-\x08\x0b-\x1f\x7f]/.test(d.text))
  return {kind,text:d.text}
 if(kind==='key'){
  const ctrl=d.ctrl===true,shift=d.shift===true
  let vk=keys.get(d.key)
  if(ctrl&&typeof d.key==='string'&&/^[A-Z0-9]$/.test(d.key))vk=d.key.charCodeAt(0)
  if(vk)return {kind,vk,ctrl,shift}
 }
 if(!point(d))return
 if(['move','click','right','double'].includes(kind))return {kind,x,y}
 if(kind==='wheel'&&bounded(Math.abs(d.delta),6)&&d.delta)return {kind,x,y,delta:d.delta}
 if(kind==='drag'&&point(d.end))return {kind,x,y,endX:d.end.x,endY:d.end.y}
}
module.exports={gesture}

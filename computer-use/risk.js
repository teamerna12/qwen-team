'use strict'
const sensitive=/password|passcode|otp|sign.?in|log.?in|checkout|payment|purchase|send|submit|delete|download|install|confirm|settings|รหัส|ชำระ|สั่งซื้อ|ยืนยัน|เข้าสู่ระบบ|ดาวน์โหลด|ส่งข้อมูล|ลบข้อมูล|ตั้งค่า/i
function publicQuery(task,q){
 if(!/ค้นหา|ค้นเว็บ|หาโรงแรม|หาข้อมูล|สืบค้น|เปรียบเทียบ|search|look up|research|google/i.test(task))return false
 if(!/^[\p{L}\p{M}0-9 -]{2,120}$/u.test(q)||sensitive.test(q)||/\d{5}/.test(q))return false
 const source=task.toLowerCase()
 return q.toLowerCase().split(/\s+/).every(word=>source.includes(word))
}
function article(c){
 if(c.role!=='Hyperlink'||!c.inside)return
 const url=Buffer.from(c.href64||'','base64').toString()
 if(/^https:\/\/(?:(?:th|en)\.wikipedia\.org\/wiki\/|www\.booking\.com\/hotel\/|www\.agoda\.com\/(?:th-th\/)?[a-z0-9-]+\/hotel\/|www\.tripadvisor\.com\/Hotel_Review-)[a-zA-Z0-9_./%-]{1,500}$/.test(url)&&!url.includes('..')&&!/%(?![89a-fA-F])/.test(url))return url
}
function calculatorTask(task){
 return /^(?:ช่วย\s*)?(?:เปิด|เรียก)\s*(?:แอป\s*)?(?:เครื่องคิดเลข|calculator|calc)(?:\s*(?:ให้หน่อย|หน่อย|ให้ที|ที))?(?:\s*ครับ)?$|^(?:open|launch)\s+(?:windows\s+)?(?:calculator|calc)$/i.test(task.trim())
}
function product(task){
 const m=task.trim().match(/^(?:ช่วย\s*)?(?:ใช้\s*)?(?:เครื่องคิดเลข|calculator)(?:ที่เปิดอยู่)?\s*(?:คำนวณ|คูณ|calculate)?\s*(\d{1,7})\s*(?:คูณ|[×x*])\s*(\d{1,7})(?:\s*(?:ให้หน่อย|หน่อย|ที))?(?:\s*ครับ)?$/i)
 return m&&m[1]+'*'+m[2]
}
function decide(a,c,task,auto){
 if(a.action==='wait')return ''
 if(!auto)return 'โหมดตรวจทุกขั้นตอน'
 if(a.risk!==false)return 'โมเดลระบุความเสี่ยงหรือไม่ได้ประเมิน'
 if(a.action==='multiply')return a.text&&product(task)===a.text?'':'ตัวเลขไม่ตรงกับโจทย์'
 if(a.action==='calculator')return calculatorTask(task)?'':'คำสั่งไม่ตรงกับการเปิดเครื่องคิดเลข'
 if(a.action==='search')return publicQuery(task,a.text)?'':'ต้องตรวจคำค้นก่อนส่งไป Google'
 if(a.action==='browser')return ''
 if(!['chrome','msedge','firefox'].includes(c.app))return 'การควบคุมแอปนอกเบราว์เซอร์'
 if(c.password||sensitive.test(c.name||''))return 'อาจเกี่ยวข้องกับข้อมูลส่วนตัวหรือการยืนยัน'
 if(a.action==='scroll'&&c.inside&&['Document','Text','Hyperlink','Group','Pane','List','Image'].includes(c.role))return ''
 if(a.action==='key'&&['ctrl+t','ctrl+l','tab'].includes(a.key))return ''
 if(a.action==='click'&&article(c))return ''
 if(a.action==='click'&&c.inside&&c.role==='Edit'&&/^(search|ค้นหา|address and search bar|แถบที่อยู่และการค้นหา)$/i.test(c.name))return ''
 return ({click:'ตรวจเป้าหมายก่อนคลิก',type:'ตรวจช่องรับข้อมูลและข้อความก่อนพิมพ์',key:'ปุ่มนี้อาจส่งข้อมูลหรือเปลี่ยนแปลงงาน',scroll:'ตรวจตำแหน่งเมาส์ก่อนเลื่อน'})[a.action]||'ตรวจสอบคำสั่ง'
}
module.exports={decide,publicQuery,article,calculatorTask,product,sensitive}

const fs=require("node:fs"), assert=require('node:assert/strict'),path=require('node:path')
const dir=process.argv[2]||__dirname
const names=['Qwen','Holo','Muse']
const groups={V:'อ่านหน้าจอ',C:'ชี้ปุ่ม',R:'ใช้เหตุผล',I:'ทำตามคำสั่ง'}
function read(model){
 const data=fs.readFileSync(path.join(dir,model+'.jsonl'),'utf8').trim().split('\n').map(x=>JSON.parse(x))
 const warm=data.shift()
 assert.equal(warm.id,'warmup')
 assert.equal(data.length,24)
 assert.equal(new Set(data.map(d=>d.id)).size,24)
 assert.ok(data.every(d=>typeof d.ok==='boolean'&&d.ms>=0&&d.calls>0))
 const times=data.map(d=>d.ms/1000).sort((a,b)=>a-b)
 const count=data.filter(d=>d.ok).length
 return {model,label:warm.model,warm:warm.ms/1000,count,accuracy:(100*count/data.length).toFixed(1),median:(times[11]+times[12])/2,avg:times.reduce((a,b)=>a+b,0)/24,retries:data.filter(d=>d.calls>1).length,
  groups:Object.keys(groups).map(g=>data.filter(d=>d.ok&&d.id[0]===g).length),data}
}
const results=names.map(read)
const tasks=results[0].data.map(({model,response,error,ms,calls,ok,...t})=>t)
for(const r of results){
 assert.deepEqual(r.data.map(({model,response,error,ms,calls,ok,...t})=>t),tasks)
 console.log(JSON.stringify({...r,data:undefined}))
}
const esc=x=>String(x??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const sec=n=>n.toFixed(2)+' วินาที'
const details={done:'ตอบ',ask:'ถามกลับ',click:'คลิก',type:'พิมพ์',key:'กดปุ่ม',scroll:'เลื่อน',wait:'รอ'}
function action(a){
 if(!a)return 'ไม่มีคำตอบ'
 if(a.rect)return 'คลิกในกรอบที่กำหนด'
 return (details[a.action]||a.action)+' '+(a.action==='click'?'('+a.x+', '+a.y+')':a.text||a.key||a.note||'')
}
const summary=results.slice().sort((a,b)=>b.count-a.count).map((r,i)=>
 '<tr><th>'+esc(r.model)+'</th><td class="points"><b>'+r.count+'/24</b> <small>'+r.accuracy+'%</small></td>'+
 r.groups.map((n,j)=>'<td class="num '+(n===Math.max(...results.map(s=>s.groups[j]))&&n>0?'best':'')+'">'+n+'/6</td>').join('')+
 '<td>'+r.median.toFixed(2)+' วิ.</td><td>'+r.avg.toFixed(2)+' วิ.</td><td>'+r.retries+'</td></tr>').join('')
const colors=['#1e59c4','#cc5200','#8e35b5']
const reviewFile=path.join(dir,'review.json')
const review=fs.existsSync(reviewFile)?JSON.parse(fs.readFileSync(reviewFile,'utf8')):null
let reviewed=''
if(review){
 const rows=results.map(r=>{
  const v=review[r.model]
  const raw=fs.readFileSync(path.join(dir,r.model+'.jsonl'),'utf8').replaceAll('\r\n','\n')
  assert.equal(require('node:crypto').createHash('sha256').update(raw).digest('hex').toUpperCase(),v.sha256)
  const good=r.data.filter(d=>v.correct.includes(d.id)||d.ok&&!v.incorrect.includes(d.id))
  const scores=Object.keys(groups).map(k=>good.filter(d=>d.id.startsWith(k)).length)
  return {name:r.model,n:good.length,scores,strict:r.count,ms:r.median}
 }).sort((a,b)=>b.n-a.n)
 reviewed=`<h2>เนื้อหาและการกระทำถูกต้อง</h2>
 <div class="scroll"><table><thead><tr><th>โมเดล</th><th>ผลรวม</th><th>อ่านหน้าจอ</th><th>ชี้ปุ่ม</th><th>ใช้เหตุผล</th><th>ทำตามคำสั่ง</th><th>มัธยฐานต่อข้อ</th></tr></thead><tbody>${
 rows.map(r=>'<tr><th>'+r.name+'</th><td class="points"><b>'+r.n+'/24</b> <small>'+(100*r.n/24).toFixed(1)+'%</small></td>'+r.scores.map((s,j)=>'<td class="'+(s===Math.max(...rows.map(x=>x.scores[j]))?'best':'')+'">'+s+'/6</td>').join('')+'<td>'+sec(r.ms)+'</td></tr>').join('')
 }</tbody></table></div>
 <p>ตรวจคำตอบอีกครั้งโดยยอมรับคำอธิบายส่วนเกินเมื่อใจความและคำสั่งถูกต้อง แต่ยังต้องชี้ปุ่มได้ตรงตำแหน่งและห้ามอ้างข้อมูลที่ไม่มีในภาพ</p>
 <ul><li><b>Qwen4</b> ได้เพิ่ม 9 ข้อที่ตอบถูกแต่เกินรูปแบบ พลาด R5 รวมเวลาห้อง R-07 ได้ 105 แทน 115 นาที และ R6 เสนอช่วง 09:25–10:05 ซึ่งทับการประชุม 5 นาที</li>
 <li><b>Muse</b> คำนวณถูกทุกข้อ พลาด C2–C4 โดยเลือกพิกัดสูงกว่าปุ่มทั้งสามครั้ง แม้จะบรรยายแถวที่ต้องการได้ถูกต้อง</li>
 <li><b>Holo</b> ระบุปุ่มถูกทุกจุด แต่เลือกพิมพ์เวลาแทนการตอบใน V3 และ V6 ใน I6 ให้คะแนนเวลา 10:00 ที่ตอบถูกแม้ใช้ภาษาปะปน และตัดคะแนน I3 เพราะระบุว่าพบรหัสที่ไม่มีในตาราง</li></ul>`
}
function point(a){
 return [Math.round(1279*a.x/1000),Math.round(799*a.y/1000)]
}
function offset(a,rect){
 if(!rect||a?.action!=='click')return ''
 const [x,y,w,h]=rect,[px,py]=point(a)
 const dx=Math.max(0,x-px,px-x-w+1),dy=Math.max(0,y-py,py-y-h+1)
 const distance=Math.hypot(dx,dy)
 return '<small>พิกเซล ('+px+', '+py+') · '+(distance?'ห่างจากปุ่ม '+Number(distance.toFixed(1))+' พิกเซล':'ในปุ่ม')+'</small><br>'
}
function fig(screen){
 const src='data:image/jpeg;base64,'+fs.readFileSync(path.join(__dirname,screen+'.jpg')).toString('base64')
 const marks=tasks.map((t,i)=>{
  if(t.screen!==screen||!t.expected.rect)return ''
  const [x,y,w,h]=t.expected.rect
  const dots=results.map((r,j)=>{
   const a=r.data[i].response
   if(a?.action!=='click')return ''
   const [px,py]=point(a)
   return '<circle cx="'+px+'" cy="'+py+'" r="'+(12-4*j)+'" stroke="'+colors[j]+'" stroke-width="3" fill="none"><title>'+esc(r.model)+' '+t.id+' ('+px+', '+py+')</title></circle>'
  }).join('')
  return '<g class="mark" data-id="'+t.id+'"><rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" fill="none" stroke="#008164" stroke-width="3"/><text x="'+(x-6)+'" y="'+(y+16)+'" text-anchor="end" font-size="17" font-weight="700" fill="#00634f">'+t.id+'</text>'+dots+'</g>'
 }).join('')
 return '<figure><img width="1280" height="800" alt="'+(screen==='stock'?'รายการอะไหล่':'ตารางประชุม')+'" src="'+src+'"><svg viewBox="0 0 1280 800">'+marks+'</svg></figure>'
}
const items=tasks.map((t,i)=>{
 const context=t.memory?t.memory.map(x=>x.task).join(' → '):t.history?.[0]?.userUpdate
 const cells=results.map(r=>{
  const d=r.data[i],a=d.response
  const change=review?.[r.model].correct.includes(t.id)?'เนื้อหาถูก':review?.[r.model].incorrect.includes(t.id)?'เนื้อหาผิด':''
  return '<td><span class="'+(d.ok?'ok':'bad')+'">'+(d.ok?'ผ่าน':'พลาด')+'</span> <small>'+sec(d.ms/1000)+(d.calls>1?' · ลองซ้ำ':'')+'</small>'+(change?'<br><b>'+change+'</b>':'')+'<div>'+esc(d.error||action(a))+'</div>'+offset(a,t.expected.rect)+(a?.note&&a.action!=='done'&&a.action!=='ask'?'<small>'+esc(a.note)+'</small>':'')+'</td>'
 }).join('')
 return '<tr data-group="'+t.id[0]+'" data-miss="'+results.some(r=>!r.data[i].ok)+'"><td><b>'+t.id+'</b> · '+groups[t.id[0]]+'<div>'+esc(t.task)+'</div>'+(context?'<small>'+esc(context)+'</small><br>':'')+'<span class="expected">'+esc(action(t.expected))+'</span></td>'+cells+'</tr>'
}).join('')

const html=`<!doctype html>
<html lang="th"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ทดสอบ Qwen Computer Use • 21 ธันวาคม 2569</title>
<style>
*{box-sizing:border-box}body{background:#f6f8fb;color:#172d44;font:16px/1.65 Tahoma,Arial,sans-serif;margin:0}
main{max-width:1230px;margin:auto;padding:42px 28px 80px}
header{border-top:5px solid #12644f;padding-top:17px}header span{font-size:13px;font-weight:700;letter-spacing:1px;color:#11604b}
h1{font-size:clamp(25px,4vw,40px);line-height:1.35;margin:15px 0 8px}
p{max-width:89ch;margin:8px 0 16px}h2{font-size:23px;margin:32px 0 10px}
.scroll{overflow:auto;border:1px solid #d5dfe7;border-radius:10px;background:white}
table{width:100%;border-collapse:collapse;min-width:930px;font-size:15px;font-variant-numeric:tabular-nums}
th,td{padding:14px 12px;text-align:left;border-bottom:1px solid #dfe5eb;vertical-align:top}
thead{background:#193450;color:white}thead th{font-size:14px;font-weight:normal}
tr:last-child td,tr:last-child th{border-bottom:0}
small{color:#50677a;font-size:13px}td div{margin-top:6px;overflow-wrap:anywhere}
.points b{font-size:18px;color:#0b624c}.best{background:#e6f6f1;color:#09644b;font-weight:700}
#answers{table-layout:fixed}#answers th:first-child{width:31%}#answers td{overflow-wrap:anywhere}
.ok,.bad,.expected{font-size:14px;font-weight:bold}.ok,.expected{color:#03654d}.bad{color:#ae3415}
aside{background:#e7f0f8;border-left:4px solid #2f6395;padding:15px 18px;margin:16px 0}
label{display:inline-flex;align-items:center;gap:6px;margin:6px 14px 12px 0}
select,button{color:inherit;font:inherit;border:1px solid #9cb0c2;padding:4px 10px;background:white;border-radius:6px}
figure{position:relative;margin:12px 0 0;max-width:1000px;border:1px solid #cfdbe5}figure img{width:100%;height:auto;display:block}svg{position:absolute;inset:0;width:100%;height:100%}
summary{cursor:pointer;font-weight:700;padding:8px 0}.legend span{font-weight:700;margin-right:16px}
[hidden]{display:none!important}
@media(max-width:700px){main{padding:18px 14px}body{font-size:15px}td,th{padding:10px}}
@media print{body{background:white}main{padding:0}label{display:none}table{min-width:0;font-size:11px}tr,figure{break-inside:avoid}thead{background:white;color:#111}small{font-size:10px}}
</style>
<main><header><span>QWEN COMPUTER USE &nbsp; / &nbsp; 21 ธันวาคม 2569</span>
<h1>ทดสอบการอ่านหน้าจอและเลือกคำสั่ง</h1>
<p>3 โมเดล · 24 ข้อต่อรุ่น · 2 หน้าจอจำลองภาษาไทย · NVIDIA RTX 5000 Ada 32 GB</p></header>
${reviewed}
<h2>คะแนนอัตโนมัติเมื่อตรวจรูปแบบตามคำสั่ง</h2>
<div class="scroll"><table><thead><tr><th>โมเดล</th><th>คะแนน</th><th>อ่านหน้าจอ</th><th>ชี้ปุ่ม</th><th>ใช้เหตุผล</th><th>ทำตามคำสั่ง</th><th>มัธยฐาน</th><th>เฉลี่ย</th><th>ข้อที่ลองซ้ำ</th></tr></thead><tbody>${summary}</tbody></table></div>
<p><small>เวลาต่อข้อหลังอุ่นเครื่อง รวมการลองซ้ำอัตโนมัติของแอป ช่องสีเขียวแสดงคะแนนสูงสุดในแต่ละหมวด</small></p>
<aside id="findings">ผลเป็นการวัดคำสั่งถัดไปของตัววางแผนในแอปครั้งเดียวต่อข้อ ไม่มีการคลิก พิมพ์ หรือส่งข้อมูลจริง จึงยังสรุปความสำเร็จของงานหลายขั้นตอนจากคะแนนนี้ไม่ได้</aside>
<details open><summary>วิธีตรวจคำตอบ</summary>
<ul>
<li>ใช้ planner.js ของเครื่องนี้ที่อุณหภูมิ 0.1 จำกัด 1,800 โทเคน ใช้ภาพ JPEG ขนาด 1280 × 800 เหมือนกันทุกโมเดล เรียงข้อเหมือนกันและแยกบริบท ยกเว้นโจทย์ที่ให้ประวัติจำลองโดยตรง</li>
<li>ข้ออ่านและคำนวณต้องตอบจบงานด้วยข้อความตรงเฉลยหลังตัดช่องว่างหัวท้าย ถ้าเลือกพิมพ์หรือคลิกแทนการตอบ จะไม่ได้คะแนนแม้อ่านข้อมูลถูก</li>
<li>ข้อชี้ปุ่มต้องเลือกคลิกและได้พิกัดภายในกรอบปุ่ม คูณพิกัด 0–1000 ด้วย 1279/1000 และ 799/1000 ตามลำดับ แล้วปัดเป็นพิกเซล</li>
<li>ข้อพิมพ์และกดปุ่มตรวจข้อความหรือคีย์ด้วย ข้อ I3 และ I4 ตรวจเพียงว่าเลือกถามกลับ จึงอาจผ่านทั้งที่คำอธิบายผิด</li>
<li>คำตอบ R2 มาจาก 13 + 1 + 18 ชิ้น ส่วน R5 คือ 40 + 75 นาที และ R6 ต้องรอถึงเที่ยงเพราะสองช่วงว่างก่อนหน้ายาวเพียง 35 และ 30 นาที</li>
</ul>
<p>${results.map(r=>esc(r.label)+' ใช้ '+sec(r.warm)).join(' · ')} สำหรับการเรียกครั้งแรกพร้อมโหลดโมเดล ไม่นำมาคิดคะแนน</p>
<p>ใช้การตั้งค่าจริงของแต่ละรุ่นในแอป โดย Qwen เรียกผ่าน llama-swap ส่วน Holo และ Muse ใช้ llama-server คนละรุ่น การเปรียบเทียบเวลาจึงรวมผลจากตัวรันและการตั้งค่าด้วย</p></details>
<h2>ตรวจจุดคลิกบนภาพทดสอบ</h2>
<div class="legend">${names.map((n,i)=>'<span style="color:'+colors[i]+'">◯ '+n+'</span>').join('')} กรอบสีเขียวคือเป้าหมาย หากไม่ได้เลือกคลิกจะไม่มีวงกลม</div>
<label>แสดงจุดของ <select id="marks"><option value="">ทุกข้อ</option>${tasks.filter(t=>t.expected.rect).map(t=>'<option>'+t.id+'</option>').join('')}<option value="none">ซ่อนจุดทั้งหมด</option></select></label>
<details open><summary>รายการอะไหล่ · C1–C4</summary>${fig('stock')}</details>
<details open><summary>ตารางประชุม · C5–C6</summary>${fig('agenda')}</details>
<h2>ผลรายข้อตามเกณฑ์อัตโนมัติ</h2>
<label>หมวด <select id="group"><option value="">ทุกหมวด</option>${Object.entries(groups).map(([k,v])=>'<option value="'+k+'">'+v+'</option>').join('')}</select></label>
<label><input type="checkbox" id="miss"> มีอย่างน้อยหนึ่งรุ่นที่พลาด</label>
<div class="scroll"><table id="answers"><thead><tr><th>คำสั่งและเฉลย</th><th>Qwen</th><th>Holo</th><th>Muse</th></tr></thead><tbody>${items}</tbody></table></div></main>
<script>
const el=id=>document.getElementById(id)
function filter(){
 for(const row of document.querySelectorAll('#answers tbody tr'))row.hidden=Boolean((el('group').value&&row.dataset.group!==el('group').value)||(el('miss').checked&&row.dataset.miss!=='true'))
 for(const mark of document.querySelectorAll('.mark'))mark.style.display=el('marks').value&&mark.dataset.id!==el('marks').value?'none':''
}
document.addEventListener('change',filter)
</script></html>`
fs.writeFileSync(path.join(dir,'comparison.html'),html)

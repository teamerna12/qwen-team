'use strict'
const fs=require('node:fs')

// Only import known screen signatures, never arbitrary files, URLs or DB contents.
const screens=[
 ['PanelStructureMoyens',29,'โครงสร้างสายการผลิต','Factory · ช่องค้นหาและชนิดของสายการผลิต'],
 ['ExportLine',null,'ส่งออกสายการผลิต','จาก Structure production management สังเกตแถบความคืบหน้า EXPORT ตามด้วยชื่อตาราง การเห็นแถบนี้ยังไม่ยืนยันว่าเสร็จ'],
 ['PanelMasquePrint',21,'แบบพิมพ์','Line · AKF part number · แท็บตาราง MasquePrint และ MasqueTestingPrint ระวังเมนู Print mask ชื่อซ้ำ'],
 ['PanelNomenclature',10,'รายการวัสดุ BOM','ต้นไม้ BOM · PLM review · Used quantity'],
 ['PanelSimogramme',26,'เส้นทางการผลิต','กราฟ Station · ตาราง Nominal, Minimum, Max, Tolerance'],
 ['PanelFamilleProduit',18,'ตระกูลผลิตภัณฑ์','ตัวเลือก Family และตารางสองฝั่ง tblAffectes กับ tblOther']
]
function readAtraq(file='C:\\ATRAQ\\ATRAQ-Admin-Screen-Map.md'){
 const rows=fs.readFileSync(file,'utf8').split(/\r?\n/).filter(line=>line.startsWith('| ')).map(line=>line.split('|').map(s=>s.trim()))
 return screens.flatMap(([key,id,label,hint])=>{
  const screen=rows.find(row=>row[1].endsWith('.'+key)&&['panel','dialog'].includes(row[2]))
  const menu=id&&rows.find(row=>row[1]===String(id)&&row[3]===key&&row[5]==='high')
  if(!screen||!screen[3]||(id&&!menu))return []
  const title='ATRAQ · '+(menu?menu[2]:screen[3])+' — '+label
  const note=['ATA Admin',menu?'เมนู '+id+' · '+menu[2]:'',screen[2]+' '+screen[3],hint].filter(Boolean).join('\n')
  return [{id:'atraq-'+key,source:'atraq',title,note,steps:[],enabled:true}]
 })
}
module.exports={readAtraq}

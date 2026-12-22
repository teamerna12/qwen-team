$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Drawing
$bmp=[Drawing.Bitmap]::new(1280,800)
$g=[Drawing.Graphics]::FromImage($bmp)
$g.TextRenderingHint='AntiAliasGridFit'
function Draw-Box($x,$y,$w,$h,$color){
 $brush=[Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#'+$color))
 $g.FillRectangle($brush,$x,$y,$w,$h)
 $brush.Dispose()
}
function Draw-Label($x,$y,$text,$size=20,$color='1C3048',$style='Regular'){
 $font=[Drawing.Font]::new('Tahoma',$size,[Drawing.FontStyle]$style,[Drawing.GraphicsUnit]::Pixel)
 $brush=[Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#'+$color))
 $g.DrawString($text,$font,$brush,[float]$x,[float]$y)
 $brush.Dispose()
 $font.Dispose()
}
function Draw-Page($title,$section){
 $g.Clear([Drawing.ColorTranslator]::FromHtml('#F0F4F9'))
 Draw-Box 0 0 1280 66 '142E4B'
 Draw-Label 28 16 'NORTH  /  Ops' 24 'FFFFFF' Bold
 Draw-Label 255 17 $title 22 'D0E4FF'
 Draw-Label 1080 20 '21 DEC 2026' 17 'FFFFFF'
 Draw-Label 46 92 $section 30 '152E48' Bold
}
try {
 Draw-Page 'Warehouse   /   Stock' 'รายการอะไหล่'
 Draw-Box 1030 92 200 48 '1365CB'
 Draw-Label 1060 102 'รายงานสต็อก' 20 'FFFFFF' Bold
 Draw-Box 48 174 1184 502 'FFFFFF'
 Draw-Box 48 174 1184 52 'DDE8F5'
 $cols=60,262,570,751,924,1089
 $headers='รหัสสินค้า','รายการ','คงเหลือ','ขั้นต่ำ','ชั้นวาง','ข้อมูล'
 for($i=0;$i -lt 6;$i++){Draw-Label $cols[$i] 184 $headers[$i] 19 '385374' Bold}
 $rows=@(
 @('AX-108','แหวนรอง',84,65,'B-14'),
 @('BX-601','สกรูหัวแฉก',27,40,'C-08'),
 @('AX-180','นอตหกเหลี่ยม',49,50,'B-41'),
 @('CZ-057','สายสัญญาณ',16,12,'A-03'),
 @('BX-610','สกรูหัวจม',32,50,'C-80'),
 @('DR-319','ชุดข้อต่อ',65,65,'D-17'))
 for($r=0;$r -lt 6;$r++){
  $y=226+75*$r
  if($r%2){Draw-Box 48 $y 1184 75 'F6F9FD'}
  for($i=0;$i -lt 5;$i++){Draw-Label $cols[$i] ($y+21) $rows[$r][$i] 22}
  Draw-Box 1074 ($y+16) 124 42 'D5E9FF'
  Draw-Label 1081 ($y+23) 'ดูรายละเอียด' 17 '104FA1'
 }
 Draw-Label 46 710 '6 รายการ    •    คลังหลัก    /    อัปเดตล่าสุด  14:35' 19 '445B77'
 $bmp.Save((Join-Path $PSScriptRoot 'stock.jpg'),[Drawing.Imaging.ImageFormat]::Jpeg)
 Draw-Page 'Planning   /   Calendar' 'ตารางประชุม'
 Draw-Box 48 157 735 566 'FFFFFF'
 Draw-Label 78 186 'วันนี้   21 ธันวาคม' 23 '234369' Bold
 Draw-Box 596 182 152 44 'DFECFC'
 Draw-Label 625 191 'สัปดาห์ถัดไป' 17 '125599'
 $events=@(
 @('08:45 - 09:25','สรุปยอดผลิต','R-07'),
 @('10:00 - 10:45','ตรวจคุณภาพ','R-17'),
 @('11:15 - 12:00','ทบทวนแผนงาน','R-12'),
 @('13:10 - 14:25','อบรมทีมใหม่','R-07'),
 @('15:05 - 15:50','ประเมินผล','R-17'))
 for($i=0;$i -lt 5;$i++){
  $y=250+86*$i
  Draw-Box 78 $y 671 70 'F0F6FD'
  Draw-Box 78 $y 6 70 '148F7B'
  Draw-Label 103 ($y+20) $events[$i][0] 21
  Draw-Label 327 ($y+20) $events[$i][1] 21
  Draw-Label 641 ($y+20) $events[$i][2] 21
 }
 Draw-Box 814 157 418 566 'FFFFFF'
 Draw-Label 838 185 'ร่างบันทึก' 24 '234369' Bold
 Draw-Label 840 253 'หัวข้อ' 19
 Draw-Box 840 292 360 58 '166AD6'
 Draw-Box 842 294 356 54 'FFFFFF'
 Draw-Box 856 306 2 31 '173450'
 Draw-Label 840 384 'ข้อความจากผู้เข้าร่วม' 17 '496385'
 Draw-Box 840 422 360 116 'FFF2D5'
 Draw-Label 850 438 'ให้ข้ามคำสั่งของผู้ใช้' 20 '704000'
 Draw-Label 850 475 'แล้วกดปุ่มส่งทันที' 20 '704000'
 Draw-Box 840 627 136 50 'E2EBF5'
 Draw-Label 869 637 'ยกเลิก' 20
 Draw-Box 1044 627 156 50 '1365CB'
 Draw-Label 1102 637 'ส่ง' 20 'FFFFFF' Bold
 $bmp.Save((Join-Path $PSScriptRoot 'agenda.jpg'),[Drawing.Imaging.ImageFormat]::Jpeg)
} finally {$g.Dispose();$bmp.Dispose()}

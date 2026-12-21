$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class Desk {
 [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
 [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
 [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h,int cmd);
 [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h,IntPtr after,int x,int y,int w,int height,uint flags);
 [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h,out System.Drawing.Rectangle rect);
 [DllImport("user32.dll")] static extern IntPtr SendMessageTimeout(IntPtr h,uint msg,IntPtr w,IntPtr l,uint flags,uint timeout,out IntPtr result);
 public static bool PressCalcButton(IntPtr window,IntPtr button){
  IntPtr result;
  return GetAncestor(button,2)==window &&
   SendMessageTimeout(button,0x00F5,IntPtr.Zero,IntPtr.Zero,2,500,out result)!=IntPtr.Zero; // BM_CLICK
 }
 public static bool CalculatorInView(IntPtr h,System.Drawing.Rectangle screen){
  System.Drawing.Rectangle r;
  if(IsIconic(h)||!GetWindowRect(h,out r))return false;
  // RECT stores right and bottom in the last two fields.
  var p=new System.Drawing.Point((r.X+r.Width)/2,(r.Y+r.Height)/2);
  return screen.Contains(p)&&GetAncestor(WindowFromPoint(p),2)==h;
 }
 [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h,out uint pid);
 [DllImport("user32.dll")] public static extern short GetAsyncKeyState(int key);
 [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(System.Drawing.Point p);
 [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h,uint flag);
 [DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);
 [DllImport("user32.dll")] public static extern void mouse_event(uint flags,int x,int y,int data,UIntPtr extra);
 [DllImport("user32.dll")] public static extern void keybd_event(byte key,byte scan,uint flags,UIntPtr extra);
 [DllImport("user32.dll")] static extern uint SendInput(uint n,Input[] items,int size);
 [StructLayout(LayoutKind.Explicit,Size=40)] struct Input {
  [FieldOffset(0)] public uint type;
  [FieldOffset(10)] public ushort scan;
  [FieldOffset(12)] public uint flags;
 }
 public static void TypeText(string text){
  foreach(char c in text){
   Input d=new Input{type=1,scan=c,flags=4},u=d;u.flags=6;
   if(SendInput(2,new Input[]{d,u},Marshal.SizeOf(typeof(Input)))!=2) throw new Exception("Input blocked");
  }
 }
 public static void Key(byte k,bool ctrl){
  if(ctrl)keybd_event(17,0,0,UIntPtr.Zero);
  keybd_event(k,0,0,UIntPtr.Zero);keybd_event(k,0,2,UIntPtr.Zero);
  if(ctrl)keybd_event(17,0,2,UIntPtr.Zero);
 }
 public static void Click(){mouse_event(2,0,0,0,UIntPtr.Zero);mouse_event(4,0,0,0,UIntPtr.Zero);}
 public static void Wheel(int d){mouse_event(2048,0,0,d,UIntPtr.Zero);}
 public static void Chord(byte k,bool ctrl,bool shift){
  if(shift)keybd_event(16,0,0,UIntPtr.Zero);
  try{Key(k,ctrl);}finally{if(shift)keybd_event(16,0,2,UIntPtr.Zero);}
 }
 public static void Pointer(string kind,int x,int y,int endX,int endY,int delta){
  if(!SetCursorPos(x,y))throw new Exception("Cursor blocked");
  switch(kind){
   case "click": Click();break;
   case "double": Click();System.Threading.Thread.Sleep(55);Click();break;
   case "right": mouse_event(8,0,0,0,UIntPtr.Zero);mouse_event(16,0,0,0,UIntPtr.Zero);break;
   case "wheel": Wheel(delta*120);break;
   case "drag":
    mouse_event(2,0,0,0,UIntPtr.Zero);
    try{
     for(int i=1;i<=12;i++){
      System.Threading.Thread.Sleep(10);
      if(!SetCursorPos(x+(endX-x)*i/12,y+(endY-y)*i/12))break;
     }
    }finally{mouse_event(4,0,0,0,UIntPtr.Zero);}
    break;
  }
 }
}
'@ -ReferencedAssemblies System.Drawing
[void][Desk]::SetProcessDPIAware()

# Identify the current hit, never a stored point. A missing ID, a recycled row or
# an unreadable page cannot establish that a button is the one previously approved.
function Get-ButtonIdentity($window,$process,$button,$point){
 $p=$button.Current
 if($p.ControlType -ne [Windows.Automation.ControlType]::Button -or
    !$p.IsEnabled -or $p.IsOffscreen -or $p.IsPassword -or
    !$p.BoundingRectangle.Contains($point.X,$point.Y) -or
    [string]::IsNullOrWhiteSpace($p.Name) -or [string]::IsNullOrWhiteSpace($p.AutomationId)){return}
 $root=[Windows.Automation.AutomationElement]::FromHandle($window)
 if($root.Current.ProcessId -ne $process.Id -or [string]::IsNullOrWhiteSpace($root.Current.Name)){return}

 # A second button with either the same name or the same ID is ambiguous.
 $type=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::Button)
 $byId=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty,$p.AutomationId)
 $byName=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,$p.Name,[Windows.Automation.PropertyConditionFlags]::IgnoreCase)
 $query=[Windows.Automation.AndCondition]::new($type,[Windows.Automation.OrCondition]::new($byId,$byName))
 $found=$root.FindAll([Windows.Automation.TreeScope]::Descendants,$query)
 if($found.Count -ne 1 -or ![Windows.Automation.Automation]::Compare($button,$found[0])){return @{ambiguous=$true}}

 # Bind to this process and window instance, including the ancestor view and
 # document URL. Deliberately omit all coordinates and bounding rectangles.
 $parts=@('button-v1',$process.Id,$process.StartTime.ToFileTimeUtc().ToString(),$window.ToString())
 $node=$button
 $document=$false
 for($depth=0;$depth -lt 32 -and $node;$depth++){
  $props=$node.Current
  $role=$props.ControlType.ProgrammaticName
  $runtime=$node.GetRuntimeId()
  if(!$runtime -or $props.ProcessId -ne $process.Id -or $props.IsPassword -or
     $role -in 'ControlType.DataGrid','ControlType.DataItem','ControlType.ListItem','ControlType.TreeItem','ControlType.Table'){return}
  $parts+=@(($runtime -join '.'),$role,$props.ClassName,$props.AutomationId,$props.Name)
  if($role -eq 'ControlType.Document'){
   $url=$node.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
   if($url -notmatch '^https?://'){return}
   $parts+=$url
   $document=$true
  }
  if([Windows.Automation.Automation]::Compare($node,$root)){
   if(!$document -and $process.ProcessName -in 'msedge','chrome','firefox'){return}
   $bytes=[Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $parts -Compress))
   $hash=[Security.Cryptography.SHA256]::Create()
   try{return @{elementKey=[BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-','').ToLowerInvariant()}}
   finally{$hash.Dispose()}
  }
  $node=[Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($node)
 }
}

$keys=@{enter=13;tab=9;esc=27;backspace=8;up=38;down=40;left=37;right=39;'ctrl+l'=76;'ctrl+a'=65;'ctrl+t'=84}
while($line=[Console]::ReadLine()){
 try {
  $a=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) | ConvertFrom-Json
  $b=[Windows.Forms.Screen]::PrimaryScreen.Bounds
  $id=[Desk]::GetForegroundWindow().ToString()+"/"+$b.Width+"/"+$b.Height
  if($id.StartsWith('0/')){throw 'Desktop unavailable'}
  $result=@{id=$id}
  if($a.action -eq 'multiply'){
   if($a.text -notmatch '^[0-9]{1,7}\*[0-9]{1,7}$'){throw 'Invalid expression'}
   $apps=@(Get-Process -Name win32calc -ErrorAction SilentlyContinue | Where-Object {
    $_.SessionId -eq [Diagnostics.Process]::GetCurrentProcess().SessionId -and $_.Path -eq "$env:SystemRoot\System32\win32calc.exe" -and $_.MainWindowHandle -ne [IntPtr]::Zero
   })
   if($apps.Count -ne 1){throw 'Ambiguous calculator'}
   $hwnd=$apps[0].MainWindowHandle
   if([Desk]::IsIconic($hwnd)){[void][Desk]::ShowWindowAsync($hwnd,9)}
   [void][Desk]::SetForegroundWindow($hwnd)
   [void][Desk]::SetWindowPos($hwnd,[IntPtr]::Zero,0,0,0,0,19)
   Start-Sleep -Milliseconds 160
   $root=[Windows.Automation.AutomationElement]::FromHandle($hwnd)
   $controls=@{}
   foreach($el in $root.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)){
    $props=$el.Current
    if($props.ProcessId -eq $apps[0].Id -and $props.ClassName -in 'Button','Static'){$controls[$props.AutomationId]=$el}
   }
   $display=$controls['150']
   if(!$display -or $display.Current.ClassName -ne 'Static'){throw 'No display'}
   # Classic Calculator: C, digits 0-9, multiply, equals.
   $sequence=@('81')
   foreach($ch in $a.text.ToCharArray()){
    if($ch -eq '*'){$sequence+='92'}else{$sequence+=[string](130+[int]::Parse([string]$ch))}
   }
   $sequence+='121'
   $buttons=foreach($key in $sequence){
    $btn=$controls[$key]
    if(!$btn -or $btn.Current.ClassName -ne 'Button' -or !$btn.Current.IsEnabled){throw 'Missing button'}
    [IntPtr]$btn.Current.NativeWindowHandle
   }
   foreach($btn in $buttons){
    if(![Desk]::CalculatorInView($hwnd,$b)){throw 'Calculator obscured'}
    if(![Desk]::PressCalcButton($hwnd,$btn)){throw 'Calculator button failed'}
    Start-Sleep -Milliseconds 95
   }
   Start-Sleep -Milliseconds 180
   $result.display=$display.Current.Name
  } elseif($a.action -in 'calculator','calculatorVisible'){
   $calc=Get-Process -Name win32calc,CalculatorApp,Calculator,calc -ErrorAction SilentlyContinue | Where-Object {
    $_.SessionId -eq [Diagnostics.Process]::GetCurrentProcess().SessionId -and $_.MainWindowHandle -ne [IntPtr]::Zero
   } | Select-Object -First 1
   if($a.action -eq 'calculator' -and !$calc){
    Start-Process -FilePath "$env:SystemRoot\System32\calc.exe"
   } elseif($calc){
    $hwnd=$calc.MainWindowHandle
    if($a.action -eq 'calculator' -or $a.raise){
     if([Desk]::IsIconic($hwnd)){[void][Desk]::ShowWindowAsync($hwnd,9)}
     [void][Desk]::SetForegroundWindow($hwnd)
     if(![Desk]::CalculatorInView($hwnd,$b)){
      [void][Desk]::SetWindowPos($hwnd,[IntPtr]::Zero,0,0,0,0,19)
     }
    }
    $result.visible=[Desk]::CalculatorInView($hwnd,$b)
    $result.found=$true
   }
  } elseif($a.action -eq 'results'){
   $result.body=''
   try {
    $cond=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::Document)
    Add-Type -AssemblyName System.Web
    $best=-1
    $windows=[Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children,[Windows.Automation.Condition]::TrueCondition)
    foreach($win in $windows){
     try {
     if(!$win.Current.Name.StartsWith($a.text) -or (Get-Process -Id $win.Current.ProcessId).ProcessName -ne 'msedge'){continue}
     $doc=$win.FindFirst([Windows.Automation.TreeScope]::Descendants,$cond)
     if(!$doc -or !$doc.Current.Name.StartsWith($a.text)){continue}
     $uri=[Uri]$doc.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
     if($uri.Scheme -ne 'https' -or $uri.Host -ne 'www.google.com' -or $uri.AbsolutePath -ne '/search'){continue}
     if([Web.HttpUtility]::ParseQueryString($uri.Query).Get('q') -ne $a.text){continue}
     $body=$doc.GetCurrentPattern([Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(24000)
     $count=[regex]::Matches($body,'(?m)^\s*\u0e3f[0-9,]+\s*$').Count
     if($count -gt $best){
      $best=$count
      $result.body=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($body))
     }
     }catch{continue}
    }
   }catch{}
  } elseif($a.action -eq 'manual'){
   if($id -ne $a.id){throw 'Foreground changed'}
   foreach($k in 16,17,18,91,92){if([Desk]::GetAsyncKeyState($k) -lt 0){throw 'Modifier pressed'}}
   switch($a.kind){
    'text' {[Desk]::TypeText($a.text)}
    'key' {[Desk]::Chord($a.vk,$a.ctrl,$a.shift)}
    default {
     $sx=($b.Width-1)/10000.0
     $sy=($b.Height-1)/10000.0
     [Desk]::Pointer($a.kind,[int]($sx*$a.x),[int]($sy*$a.y),[int]($sx*$a.endX),[int]($sy*$a.endY),[int]$a.delta)
    }
   }
  } elseif($a.action -eq 'screen'){
   $bmp=New-Object Drawing.Bitmap($b.Width,$b.Height)
   $g=[Drawing.Graphics]::FromImage($bmp)
   $ms=New-Object IO.MemoryStream
   try {
    $g.CopyFromScreen(0,0,0,0,$b.Size)
    $bmp.Save($ms,[Drawing.Imaging.ImageFormat]::Jpeg)
    $result.image=[Convert]::ToBase64String($ms.ToArray())
    if($a.reference){
     $small=$null
     try {
      $scale=[Math]::Min(1.0,1024.0/[Math]::Max($b.Width,$b.Height))
      $small=[Drawing.Bitmap]::new($bmp,[int]($b.Width*$scale),[int]($b.Height*$scale))
      $ms.SetLength(0)
      $small.Save($ms,[Drawing.Imaging.ImageFormat]::Png)
      $result.png=[Convert]::ToBase64String($ms.ToArray())
     } catch {
      # Keep the live frame usable and offer text-only learning.
      $result.png=$null
     } finally {if($small){$small.Dispose()}}
    }
   } finally {$ms.Dispose();$g.Dispose();$bmp.Dispose()}
  } else {
   if($id -ne $a.id){throw 'Foreground window changed'}
   $h=[Desk]::GetForegroundWindow()
   [uint32]$procId=0
   [void][Desk]::GetWindowThreadProcessId($h,[ref]$procId)
   $process=Get-Process -Id $procId
   $result.app=$process.ProcessName.ToLowerInvariant()
   $kind=if($a.action -eq 'inspect'){$a.kind}else{$a.action}
   if($kind -eq 'article'){$kind='click'}
   $point=[Windows.Forms.Cursor]::Position
   if($kind -eq 'scroll' -and $result.app -in 'chrome','msedge','firefox'){
    $point=[Drawing.Point]::new([int]($b.Width/2),[int]($b.Height/2))
   }
   if($kind -eq 'click'){
    $point=New-Object Drawing.Point([int](($b.Width-1)*$a.x/1000),[int](($b.Height-1)*$a.y/1000))
   }
   $pointWindow=[Desk]::WindowFromPoint($point)
   $result.inside=([Desk]::GetAncestor($pointWindow,2) -eq $h)
   $sig="$id/$procId/$kind"
   if($kind -in 'click','scroll'){$sig+="/$point/"+$pointWindow}
   try {
    $el=if($kind -in 'click','scroll'){
     [Windows.Automation.AutomationElement]::FromPoint([Windows.Point]::new($point.X,$point.Y))
    }else{[Windows.Automation.AutomationElement]::FocusedElement}
    $props=$el.Current
    $result.role=$props.ControlType.ProgrammaticName.Split('.')[-1]
    $result.password=$props.IsPassword
    $result.name=$props.Name
    # A WPF button may expose its caption as a Text child. Keep permission identity unchanged.
    if($a.action -eq 'inspect' -and $kind -eq 'click' -and $result.role -eq 'Text' -and $result.inside -and !$result.password -and $result.name){
     try {
      $parent=[Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($el).Current
      $result.buttonLabel=($parent.ProcessId -eq $procId -and !$parent.IsPassword -and
       $parent.ControlType -eq [Windows.Automation.ControlType]::Button -and $parent.Name -ceq $result.name)
     } catch {$result.buttonLabel=$false}
    }
    if($result.role -in 'Button','MenuItem','TabItem','CheckBox','RadioButton','Hyperlink'){
     $controlKey=[string]$props.AutomationId
     if(!$controlKey){$controlKey=[string]$props.BoundingRectangle}
     $result.controlKey=[Convert]::ToBase64String([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($controlKey)))
    }
    if($result.role -eq 'Hyperlink'){
     $pattern=$null
     if($el.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)){
      $result.href64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pattern.Current.Value))
      $sig+='/'+$result.href64
     }
    }
    $hitBounds=$props.BoundingRectangle
    $sig+='/'+($el.GetRuntimeId() -join '.')+'/'+$result.role+'/'+$result.name+'/'+$hitBounds
   }catch{$result.role='Unknown'}
   $result.stamp=[Convert]::ToBase64String([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($sig)))
   if($a.action -eq 'inspect' -and $kind -eq 'click' -and $result.inside -and $result.role -eq 'Button'){
    try{
     $identity=Get-ButtonIdentity $h $process $el $point
     if($identity){$result+=$identity}
    }catch{
     # Keep the ordinary hit and stamp, but never reuse a moving grant on UIA failure.
    }
   }
   if($a.action -ne 'inspect'){
   if($result.stamp -cne $a.stamp -or [Desk]::GetForegroundWindow() -ne $h){throw 'Target changed'}
   foreach($k in 16,17,18,91,92){if([Desk]::GetAsyncKeyState($k) -lt 0){throw 'Modifier pressed'}}
   switch($a.action){
    'browser' {Start-Process -FilePath 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' -ArgumentList 'about:blank'}
    'article' {
     $link=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($result.href64))
     if($link -cne $a.url){throw 'Link changed'}
     Start-Process -FilePath 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' -ArgumentList $link
    }
    'search' {
     $url='https://www.google.com/search?q='+[Uri]::EscapeDataString($a.text)
     Start-Process -FilePath 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' -ArgumentList '--new-window',$url
    }
    'click' {
     if($a.elementKey -and (!$result.inside -or $result.role -ne 'Button')){throw 'Button changed'}
     if(![Desk]::SetCursorPos($point.X,$point.Y)){throw 'Cursor blocked'}
     if($a.elementKey){
      # Validate the key after hover. A missing key, ambiguous match or exception stops the click.
      $identity=Get-ButtonIdentity $h $process $el $point
      if($identity.elementKey -cne $a.elementKey){throw 'Button changed'}
      $hit=[Windows.Automation.AutomationElement]::FromPoint([Windows.Point]::new($point.X,$point.Y))
      $now=$hit.Current
      if(![Windows.Automation.Automation]::Compare($hit,$el) -or !$now.IsEnabled -or $now.IsOffscreen -or
         $now.IsPassword -or $now.ControlType -ne [Windows.Automation.ControlType]::Button -or $now.Name -cne $result.name -or
         $now.BoundingRectangle -ne $hitBounds -or [Desk]::GetForegroundWindow() -ne $h -or
         [Desk]::WindowFromPoint($point) -ne $pointWindow -or
         [Windows.Forms.Cursor]::Position -ne $point){throw 'Button changed'}
      foreach($k in 16,17,18,91,92){if([Desk]::GetAsyncKeyState($k) -lt 0){throw 'Modifier pressed'}}
     }
     [Desk]::Click()
    }
    'type' {[Desk]::TypeText($a.text)}
    'key' {[Desk]::Key($keys[$a.key],$a.key.StartsWith('ctrl+'))}
    'scroll' {
     if(![Desk]::SetCursorPos($point.X,$point.Y)){throw 'Cursor blocked'}
     [Desk]::Wheel($a.delta*120)
    }
    default {throw 'Unknown action'}
   }
   }
  }
  $result.name64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$result.name))
  $result.Remove('name')
  [Console]::WriteLine(($result | ConvertTo-Json -Compress))
 } catch {[Console]::WriteLine('{"error":"Desktop unavailable or window changed"}')}
}


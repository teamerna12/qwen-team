# Run under Windows PowerShell. Inspect only this invisible, non-activating WPF
# fixture. Give the desktop worker an empty input stream so it cannot run actions.
$ErrorActionPreference='Stop'
$inputReader=[Console]::In
try{
 [Console]::SetIn([IO.TextReader]::Null)
 . "$PSScriptRoot\desktop.ps1"
}finally{[Console]::SetIn($inputReader)}

Add-Type -AssemblyName PresentationFramework,PresentationCore,System.Xaml
Add-Type -ReferencedAssemblies PresentationFramework,PresentationCore,WindowsBase,System.Xaml -TypeDefinition @'
using System;
using System.Threading;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Threading;
public class ButtonFixture : Window {
 readonly Button first = new Button {Content="Calculate",Width=90,Height=32};
 readonly Button second = new Button {Content="Next",Width=90,Height=32};
 public IntPtr Hwnd;
 ButtonFixture(){
  ShowInTaskbar=false;ShowActivated=false;WindowStyle=WindowStyle.None;AllowsTransparency=true;Opacity=0;
  IsHitTestVisible=false;Title="Test Window";Left=65;Top=50;Height=160;Width=320;
  Canvas panel=new Canvas();panel.Children.Add(first);panel.Children.Add(second);Content=panel;
  Canvas.SetLeft(first,15);Canvas.SetTop(first,25);Canvas.SetLeft(second,15);Canvas.SetTop(second,90);
  AutomationProperties.SetAutomationId(first,"btnCalculate");
  AutomationProperties.SetAutomationId(second,"btnNext");
 }
 public static ButtonFixture Open(){
  ButtonFixture f=null;
  using(var ready = new ManualResetEvent(false)){
   Thread t = new Thread(delegate(){
    f = new ButtonFixture();
    f.ContentRendered += delegate{f.Hwnd=new WindowInteropHelper(f).Handle;ready.Set();};
    f.Show();
    Dispatcher.Run();
   });
   t.IsBackground=true;t.SetApartmentState(ApartmentState.STA);t.Start();
   if(!ready.WaitOne(5000))throw new Exception("WPF fixture timed out");
  }
  return f;
 }
 public void Change(string change){
  Dispatcher.Invoke((Action)delegate{
   if(change=="move")Canvas.SetLeft(first,140);
   if(change=="rename")Title="Different context";
   if(change=="duplicate")second.Content=first.Content;
   if(change=="duplicateId"){second.Content="Next";AutomationProperties.SetAutomationId(second,"btnCalculate");}
   if(change=="disable")first.IsEnabled=false;
   if(change=="close"){Close();Dispatcher.InvokeShutdown();return;}
   UpdateLayout();
  });
 }
}
'@
$window=[ButtonFixture]::Open()
try{
 $proc=Get-Process -Id $PID
 $root=[Windows.Automation.AutomationElement]::FromHandle($window.Hwnd)
 $byName=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,'Calculate')
 $button=$root.FindFirst([Windows.Automation.TreeScope]::Descendants,$byName)
 function Get-TestPoint {
  $rect=$button.Current.BoundingRectangle
  [Drawing.Point]::new([int]$rect.X+5,[int]$rect.Y+5)
 }
 function Read-TestButton {
  Get-ButtonIdentity $window.Hwnd $proc $button (Get-TestPoint)
 }
 $original=Read-TestButton
 if($original.elementKey -cnotmatch '^[a-f0-9]{64}$'){throw 'No verified ID'}
 $oldPoint=Get-TestPoint
 $window.Change('move')
 if(Get-ButtonIdentity $window.Hwnd $proc $button $oldPoint){throw 'Old point still accepted'}
 if((Read-TestButton).elementKey -cne $original.elementKey){throw 'Moved button should match'}
 $window.Change('rename')
 $renamed=Read-TestButton
 if(!$renamed.elementKey -or $renamed.elementKey -ceq $original.elementKey){throw 'Changed window title should invalidate'}
 foreach($change in 'duplicate','duplicateId'){
  $window.Change($change)
  if(!(Read-TestButton).ambiguous){throw "Not rejected: $change"}
 }
 $window.Change('disable')
 if(Read-TestButton){throw 'Disabled button still allowed'}
 Write-Output 'PASS Windows UI Automation button identity, movement, context, duplicates and disabled state'
}finally{$window.Change('close')}

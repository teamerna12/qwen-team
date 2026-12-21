$serverId=[int](Get-Content "$PSScriptRoot\private\pid")
$p=Get-CimInstance Win32_Process -Filter "ProcessId=$serverId"
if($p.Name -eq 'node.exe' -and $p.CommandLine -like "*$PSScriptRoot\server.js*"){Stop-Process -Id $serverId}


$ErrorActionPreference='Stop'
$root=$PSScriptRoot
$private=Join-Path $root 'private'
$log=Join-Path $private 'startup.log'
$modelRoot='C:\ProgramData\QwenTeam-Private-f424a692b9'
$node='C:\Program Files\nodejs\node.exe'
$server=Join-Path $root 'server.js'
$ip='10.83.16.47'
$lock=[Threading.Mutex]::new($false,'Local\QwenComputerUseLogin8843')
function Write-StartupLog([string]$Message){
    Add-Content -LiteralPath $log -Value ("{0:s} {1}" -f (Get-Date),$Message) -Encoding UTF8
}
function Test-LocalListener([int]$Port){
    return [bool]([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq $Port -and $_.Address.ToString() -eq '127.0.0.1' })
}
function Test-ComputerUseReady {
    if(!(Test-LocalListener 8843)){return $false}
    $pidFile=Join-Path $private 'pid'
    if(!(Test-Path -LiteralPath $pidFile)){return $false}
    $web=Get-Process -Id ([int](Get-Content -LiteralPath $pidFile)) -ErrorAction SilentlyContinue
    return ($web.Path -eq $node -and $web.SessionId -eq [Diagnostics.Process]::GetCurrentProcess().SessionId)
}
if(!$lock.WaitOne(0)){exit 0}
try {
    Write-StartupLog 'Logon check started'
    if(!(Test-LocalListener 8080)){
        $proxy=Join-Path $modelRoot 'bin\llama-swap.exe'
        $config=Join-Path $modelRoot 'llama-swap.yaml'
        Start-Process -FilePath $proxy -WorkingDirectory $modelRoot -WindowStyle Hidden -ArgumentList @('-config',('"'+$config+'"'),'-listen','127.0.0.1:8080') -RedirectStandardOutput "$private\proxy.log" -RedirectStandardError "$private\proxy-error.log"
        Write-StartupLog 'Started model proxy on loopback'
    }
    $attempts=0
    for($i=0;$i -lt 120;$i++){
        if(Test-ComputerUseReady){
            if(Test-LocalListener 8080){
                Write-StartupLog "Ready: web 8843, model proxy 8080, web starts $attempts"
                exit 0
            }
        }elseif(!(Test-LocalListener 8843)){
            $addresses=[Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
                Where-Object OperationalStatus -eq 'Up' |
                ForEach-Object { $_.GetIPProperties().UnicastAddresses.Address.IPAddressToString }
            if($ip -in $addresses -and $attempts -lt 3 -and (!$child -or $child.HasExited)){
                $attempts++
                $child=Start-Process -FilePath $node -WorkingDirectory $root -WindowStyle Hidden -ArgumentList @('"'+$server+'"') -PassThru -RedirectStandardOutput "$private\out.log" -RedirectStandardError "$private\error.log"
                Write-StartupLog "Started web PID $($child.Id)"
            }
        }
        Start-Sleep -Seconds 3
    }
    throw "Timeout waiting for $ip or ports 8843 and 8080"
} catch {
    Write-StartupLog $_.Exception.Message
    exit 1
} finally {
    $lock.ReleaseMutex()
    $lock.Dispose()
}

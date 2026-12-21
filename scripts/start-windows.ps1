# Windows sign-in entry point. No runtime key is passed on the command line.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
$root = (Get-Location).Path
$state = Join-Path $root '.sam'
$conda = Join-Path $env:USERPROFILE 'miniconda3\Scripts\conda.exe'
function Test-SamListener([int]$Port) {
    return [bool]([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq $Port })
}
if (!(Test-SamListener 8765)) {
    Start-Process -FilePath $conda -WorkingDirectory $root -WindowStyle Hidden -ArgumentList 'run --no-capture-output -n sam python -m sam serve' -RedirectStandardError "$state\sam.err.log" -RedirectStandardOutput "$state\sam.log"
}
for ($i=0; $i -lt 60 -and !(Test-SamListener 8765); $i++) {
    Start-Sleep -Seconds 1
}
if (!(Test-SamListener 8765)) { throw 'Sam failed to start. See .sam\sam.err.log' }
$userKey = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'SamSupervisor\runtime.dpapi'
if (!(Test-SamListener 8766) -and ((Test-Path $userKey) -or (Test-Path "$state\runtime.dpapi"))) {
    $server = Get-NetTCPConnection -LocalPort 8765 -State Listen
    $process = Get-Process -Id $server.OwningProcess
    if ($process.Path -ne "$env:USERPROFILE\miniconda3\envs\sam\python.exe") {
        throw 'Unexpected listener on Sam port'
    }
    & "$state\start-tunnel.ps1" *> "$state\tunnel.log"
}

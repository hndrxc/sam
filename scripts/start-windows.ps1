# Windows sign-in entry point. No runtime key is passed on the command line.
param([switch]$Watch)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
$root = (Get-Location).Path
$state = Join-Path $root '.sam'
$conda = Join-Path $env:USERPROFILE 'miniconda3\Scripts\conda.exe'
function Test-SamListener([int]$Port) {
    return [bool]([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq $Port })
}
if ($Watch) {
    $lock = [Threading.Mutex]::new($false, 'Local\SamPlaygroundWatch')
    try {
        try { $acquired = $lock.WaitOne(0) }
        catch [Threading.AbandonedMutexException] { $acquired = $true }
        if (!$acquired) { return }
        $tunnelStarter = $null
        while ($true) {
            try {
                if (!(Test-SamListener 8765) -or (!(Test-SamListener 8766) -and
                        (!$tunnelStarter -or $tunnelStarter.HasExited))) {
                    $tunnelStarter = Start-Process -FilePath "$PSHOME\powershell.exe" -WindowStyle Hidden -PassThru -WorkingDirectory $root -ArgumentList ('-NoProfile -NonInteractive -File "' + $PSCommandPath + '"') -RedirectStandardError "$state\launcher.err.log" -RedirectStandardOutput "$state\launcher.log"
                    # Allow Conda and the tunnel to bind before rechecking.
                    Start-Sleep -Seconds 10
                }
                Set-Content -LiteralPath "$state\watch.status" -Value "$PID $([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
            } catch {
                Set-Content -LiteralPath "$state\watch.status" -Value "$PID $($_.Exception.GetType().Name)"
            }
            Start-Sleep -Seconds 30
        }
    } finally {
        if ($acquired) { $lock.ReleaseMutex() }
        $lock.Dispose()
    }
    return
}
if (!(Test-SamListener 8765)) {
    $package = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
    if ($package) {
        $env:CODEX_APP_RUNTIME_CLI_PATH = Join-Path $package.InstallLocation 'app\resources\codex.exe'
    }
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
    # A launcher inherited from pwsh can resolve PS7 modules in Windows PowerShell.
    Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1"
    & "$state\start-tunnel.ps1"
}

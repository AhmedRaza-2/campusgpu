<#
.SYNOPSIS
  Install the CampusGPU agent on a Windows lab PC. Run in an elevated PowerShell (as Administrator).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install_agent.ps1 -Server http://10.10.1.5:8000 -Code K7M2P9QX

.EXAMPLE
  # jobs use an existing Python that already has PyTorch/TensorFlow installed
  powershell -ExecutionPolicy Bypass -File install_agent.ps1 -Server https://gpu.uni.edu.pk -Code K7M2P9QX `
      -Lab "CS Lab 2" -JobsPython "C:\ProgramData\miniconda3\envs\ml\python.exe"

.NOTES
  * The agent only makes OUTBOUND connections to the server (HTTPS/WebSocket). No firewall ports are opened.
  * By default it runs as a dedicated, non-admin local account "campusgpu", so students' code never runs
    with administrator rights. Use -RunAsSystem only for quick tests.
  * Re-running the script upgrades the agent files and re-registers the task (a new -Code is only needed
    the first time or after uninstalling).
#>
param(
    [Parameter(Mandatory = $true)] [string]$Server,
    [string]$Code = "",
    [string]$Name = $env:COMPUTERNAME,
    [string]$Lab = "",
    [ValidateSet("process", "docker")] [string]$Runner = "process",
    [string]$Python = "",
    [string]$JobsPython = "",
    [string]$InstallDir = "$env:ProgramFiles\CampusGPU",
    [string]$DataDir = "$env:ProgramData\CampusGPU",
    [int]$SimulateGpus = 0,
    [switch]$RunAsSystem
)

$ErrorActionPreference = "Stop"
$TaskName = "CampusGPU Agent"
$Account = "campusgpu"

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }

# ---- 0. checks -------------------------------------------------------------------
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Please run this script in PowerShell opened with 'Run as administrator'."
}
$Source = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path (Join-Path $Source "campusgpu_agent\__main__.py"))) {
    throw "Run this script from the 'agent' folder of CampusGPU (campusgpu_agent was not found next to it)."
}
if (-not $Python) {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { $Python = (& py -3 -c "import sys; print(sys.executable)").Trim() }
    else {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($cmd) { $Python = $cmd.Source }
    }
}
if (-not $Python -or -not (Test-Path $Python)) { throw "Python 3.10+ not found. Install it from python.org (tick 'for all users') or pass -Python." }
$ver = & $Python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$ver -lt [version]"3.10") { throw "Python $ver is too old; 3.10 or newer is needed." }
if ($SimulateGpus -eq 0) {
    $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if (-not $smi) { Write-Warning "nvidia-smi was not found. Install the NVIDIA driver, or use -SimulateGpus N for testing." }
}

# ---- 1. files and virtual environment ------------------------------------------------
Step "Copying the agent to $InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2 }
Copy-Item -Recurse -Force (Join-Path $Source "campusgpu_agent") $InstallDir
Copy-Item -Force (Join-Path $Source "requirements.txt") $InstallDir

Step "Creating the Python environment"
$venv = Join-Path $InstallDir "venv"
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) { & $Python -m venv $venv }
$vpy = Join-Path $venv "Scripts\python.exe"
& $vpy -m pip install --quiet --upgrade pip
& $vpy -m pip install --quiet -r (Join-Path $InstallDir "requirements.txt")

# ---- 2. enrol with the server ----------------------------------------------------------------
$config = Join-Path $DataDir "config.json"
if (-not (Test-Path $config)) {
    if (-not $Code) { throw "This PC is not enrolled yet: pass -Code (create one in the portal under Admin > Lab PCs)." }
    Step "Enrolling '$Name' with $Server"
    $regArgs = @("-m", "campusgpu_agent", "register", "--server", $Server, "--code", $Code, "--name", $Name,
              "--lab", $Lab, "--runner", $Runner, "--home", $DataDir)
    if ($JobsPython) { $regArgs += @("--python", $JobsPython) }
    if ($SimulateGpus -gt 0) { $regArgs += @("--simulate-gpus", "$SimulateGpus") }
    Push-Location $InstallDir
    try { & $vpy @regArgs; if ($LASTEXITCODE -ne 0) { throw "Enrollment failed (see message above)." } }
    finally { Pop-Location }
} else {
    Step "Already enrolled ($config); keeping the existing identity"
}

# ---- 3. service account and permissions ------------------------------------------------------
if (-not $RunAsSystem) {
    Step "Preparing the non-admin account '$Account'"
    $plain = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 28 | ForEach-Object { [char]$_ }) + "!a7"
    $secure = ConvertTo-SecureString $plain -AsPlainText -Force
    if (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue) {
        Set-LocalUser -Name $Account -Password $secure -PasswordNeverExpires $true
    } else {
        New-LocalUser -Name $Account -Password $secure -PasswordNeverExpires -AccountNeverExpires `
            -Description "Runs CampusGPU jobs" | Out-Null
    }
    if ($Runner -eq "docker") {
        try { Add-LocalGroupMember -Group "docker-users" -Member $Account -ErrorAction Stop } catch { }
    }
    & icacls $DataDir /grant "${Account}:(OI)(CI)M" /T /Q | Out-Null
}

# ---- 4. scheduled task: start at boot, restart on failure ---------------------------------------
Step "Registering the '$TaskName' task"
$action = New-ScheduledTaskAction -Execute $vpy -Argument "-m campusgpu_agent run --home `"$DataDir`"" -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew
if ($existing) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }
if ($RunAsSystem) {
    Write-Warning "Jobs will run as SYSTEM. Use this only for testing."
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $taskPrincipal | Out-Null
} else {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -User "$env:COMPUTERNAME\$Account" -Password $plain -RunLevel Limited | Out-Null
}
Start-ScheduledTask -TaskName $TaskName

Step "Done"
Write-Host "The agent is running and starts automatically after every reboot."
Write-Host "Logs:    $DataDir\agent.log"
Write-Host "Status:  Get-ScheduledTask -TaskName '$TaskName' | Get-ScheduledTaskInfo"
Write-Host "Remove:  powershell -ExecutionPolicy Bypass -File uninstall_agent.ps1"

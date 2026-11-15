<#
.SYNOPSIS
  Install the CampusGPU agent on a Windows lab PC. Needs an elevated PowerShell (Run as administrator).

  Most people never run this by hand: the portal (Admin > Lab PCs > Add a lab PC) gives a one-line
  command or a file to double-click that downloads this folder and calls this script.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install_agent.ps1 -Server https://gpu.example.org -Code K7M2P9QX

.EXAMPLE
  # also set up PyTorch + JupyterLab for the jobs (big download), name the lab
  powershell -ExecutionPolicy Bypass -File install_agent.ps1 -Server http://10.10.1.5:8000 -Code K7M2P9QX -Lab "CS Lab 2" -InstallMl

.EXAMPLE
  # no admin rights, no background service: enrol and print the command that runs the agent in a window
  powershell -ExecutionPolicy Bypass -File install_agent.ps1 -Server http://localhost:8000 -Code K7M2P9QX -NoService -SimulateGpus 1

.NOTES
  * The agent only makes OUTBOUND connections to the server (HTTPS/WebSocket). No firewall ports are opened.
  * By default it runs as a dedicated, non-admin local account "campusgpu", so students' code never runs
    with administrator rights. Use -RunAsSystem only for quick tests.
  * Re-running the script upgrades the agent files and re-registers the task. A new -Code is only needed
    the first time. A different -Server on a re-run just points the existing identity at the new address.
#>
param(
    [Parameter(Mandatory = $true)] [string]$Server,
    [string]$Code = "",
    [string]$Name = $env:COMPUTERNAME,
    [string]$Lab = "",
    [ValidateSet("process", "docker")] [string]$Runner = "process",
    [string]$Python = "",
    [string]$JobsPython = "",
    [switch]$InstallMl,
    [string]$TorchIndex = "cu121",
    [string]$MlDir = "$env:SystemDrive\CampusGPU-jobs",
    [string]$InstallDir = "$env:ProgramFiles\CampusGPU",
    [string]$DataDir = "$env:ProgramData\CampusGPU",
    [int]$SimulateGpus = 0,
    [switch]$RunAsSystem,
    [switch]$NoService,
    [switch]$NoKeepAwake
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
if ($NoService -and -not $PSBoundParameters.ContainsKey("MlDir")) {
    $MlDir = "$env:LOCALAPPDATA\CampusGPU-jobs"   # without admin rights C:\ is not writable
}
$TaskName = "CampusGPU Agent"
$Account = "campusgpu"
$grantMlDir = $false
$Server = $Server.TrimEnd("/")

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Info($text) { Write-Host "    $text" }

# Run a native program and stop if it fails (PowerShell does not do that by itself).
function Run([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "'$Exe $($Arguments -join ' ')' failed with exit code $LASTEXITCODE" }
}

# "3.12" for a working Python, $null otherwise (also rejects the Microsoft Store stub).
function Get-PythonVersion([string]$Exe) {
    try {
        $v = & $Exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v) { return ($v | Select-Object -First 1).Trim() }
    } catch { }
    return $null
}

# First usable Python between MinVersion and MaxVersion. Machine-wide installs come first because the
# non-admin service account can read those.
function Find-Python([string]$Preferred, [string]$MinVersion = "3.10", [string]$MaxVersion = "3.99") {
    $candidates = @()
    if ($Preferred) { $candidates += $Preferred }
    foreach ($v in "312", "311", "313", "310") { $candidates += "$env:ProgramFiles\Python$v\python.exe" }
    foreach ($v in "312", "311", "313", "310") { $candidates += "$env:LOCALAPPDATA\Programs\Python\Python$v\python.exe" }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($sel in "-3.12", "-3.11", "-3.13", "-3.10") {
            try { $p = (& py $sel -c "import sys; print(sys.executable)" 2>$null); if ($LASTEXITCODE -eq 0 -and $p) { $candidates += $p.Trim() } } catch { }
        }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    foreach ($c in $candidates) {
        if (-not $c -or -not (Test-Path $c)) { continue }
        $ver = Get-PythonVersion $c
        if ($ver -and ([version]$ver -ge [version]$MinVersion) -and ([version]$ver -le [version]$MaxVersion)) { return $c }
    }
    return $null
}

function Install-PythonWithWinget {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { return $false }
    $scope = "machine"
    if ($NoService) { $scope = "user" }   # no administrator rights: install for this user only
    Info "Installing Python 3.12 ($scope) with winget (a few minutes) ..."
    & winget install -e --id Python.Python.3.12 --scope $scope --silent --accept-package-agreements --accept-source-agreements | Out-Null
    return $true
}

# Windows only starts a background task as an account that holds the "Log on as a batch job" right.
# Task Scheduler usually grants it by itself, but not on every PC, so grant it explicitly (LSA API).
$LsaSource = @"
using System;
using System.Runtime.InteropServices;
using System.Security.Principal;
public static class CgpuLsa {
    [StructLayout(LayoutKind.Sequential)] struct LSA_UNICODE_STRING { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }
    [StructLayout(LayoutKind.Sequential)] struct LSA_OBJECT_ATTRIBUTES { public int Length; public IntPtr RootDirectory; public IntPtr ObjectName; public uint Attributes; public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService; }
    [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr systemName, ref LSA_OBJECT_ATTRIBUTES attributes, uint access, out IntPtr handle);
    [DllImport("advapi32.dll")] static extern uint LsaAddAccountRights(IntPtr handle, byte[] sid, LSA_UNICODE_STRING[] rights, uint count);
    [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr handle);
    [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint status);
    public static int Grant(string account, string right) {
        SecurityIdentifier sid = (SecurityIdentifier)new NTAccount(account).Translate(typeof(SecurityIdentifier));
        byte[] sidBytes = new byte[sid.BinaryLength];
        sid.GetBinaryForm(sidBytes, 0);
        LSA_OBJECT_ATTRIBUTES attrs = new LSA_OBJECT_ATTRIBUTES();
        attrs.Length = Marshal.SizeOf(typeof(LSA_OBJECT_ATTRIBUTES));
        IntPtr handle;
        uint status = LsaOpenPolicy(IntPtr.Zero, ref attrs, 0x00000810, out handle); // POLICY_CREATE_ACCOUNT | POLICY_LOOKUP_NAMES
        if (status != 0) return LsaNtStatusToWinError(status);
        LSA_UNICODE_STRING name = new LSA_UNICODE_STRING();
        name.Buffer = Marshal.StringToHGlobalUni(right);
        name.Length = (ushort)(right.Length * 2);
        name.MaximumLength = (ushort)((right.Length + 1) * 2);
        try { status = LsaAddAccountRights(handle, sidBytes, new LSA_UNICODE_STRING[] { name }, 1); }
        finally { Marshal.FreeHGlobal(name.Buffer); LsaClose(handle); }
        return status == 0 ? 0 : LsaNtStatusToWinError(status);
    }
}
"@

function Grant-BatchLogon([string]$AccountName) {
    try {
        if (-not ("CgpuLsa" -as [type])) { Add-Type -TypeDefinition $LsaSource -Language CSharp }
        $rc = [CgpuLsa]::Grant($AccountName, "SeBatchLogonRight")
        if ($rc -ne 0) { Write-Warning "Could not give '$AccountName' the right to run background tasks (Windows error $rc)." }
    } catch { Write-Warning "Could not give '$AccountName' the right to run background tasks: $($_.Exception.Message)" }
}

# $true once the task has really been started by Task Scheduler (0x41303 = "has not run yet").
function Wait-TaskStarted([string]$Name, [datetime]$Since, [int]$Seconds = 20) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        Start-Sleep -Seconds 1
        $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
        $info = Get-ScheduledTaskInfo -TaskName $Name -ErrorAction SilentlyContinue
        if (-not $task -or -not $info) { return $false }
        if ($task.State -eq "Running") { return $true }
        if ($info.LastTaskResult -ne 267011 -and $info.LastRunTime -ge $Since.AddSeconds(-2)) { return $true }
    }
    return $false
}

# The service account can only use a Python that it is allowed to read (not one inside another user's profile).
function Grant-PythonAccess([string]$PythonExe) {
    if ($RunAsSystem -or $NoService) { return }
    $root = (& $PythonExe -c "import sys; print(sys.base_prefix)").Trim()
    if ($root -like "$env:SystemDrive\Users\*") {
        Info "Python lives in a user profile; letting the '$Account' account read it: $root"
        & icacls $root /grant "${Account}:(OI)(CI)RX" /T /Q | Out-Null
    }
}

# ---- 0. checks -------------------------------------------------------------------
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin -and -not $NoService) {
    throw "Please run this script in PowerShell opened with 'Run as administrator' (or add -NoService to try it without a background service)."
}
$Source = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path (Join-Path $Source "campusgpu_agent\__main__.py"))) {
    throw "Run this script from the 'agent' folder of CampusGPU (campusgpu_agent was not found next to it)."
}

Step "Checking that this PC can reach the server"
# A free Cloudflare tunnel is often slow on its first requests, so try several times before giving up.
$health = $null
$lastError = ""
for ($attempt = 1; $attempt -le 6 -and -not $health; $attempt++) {
    try {
        # Same call the download step uses (that one works), then parse the JSON ourselves.
        $r = Invoke-WebRequest "$Server/api/health" -TimeoutSec 25 -UseBasicParsing
        $health = $r.Content | ConvertFrom-Json
    } catch {
        $lastError = $_.Exception.Message
        Info "Attempt $attempt of 6 (PowerShell) failed: $lastError"
    }
    if (-not $health) {
        # Second route: curl.exe ships with Windows 10/11 and has its own network stack.
        $curl = Join-Path $env:SystemRoot "System32\curl.exe"
        if (Test-Path $curl) {
            try {
                $out = & $curl -s -S --max-time 25 "$Server/api/health" 2>&1 | Out-String
                if ($out -match '"ok"\s*:\s*true') { $health = $out | ConvertFrom-Json }
                elseif ($out.Trim()) { $lastError = "curl: " + $out.Trim() }
            } catch { $lastError = "curl: $($_.Exception.Message)" }
        }
    }
    if (-not $health -and $attempt -lt 6) { Start-Sleep -Seconds 5 }
}
if (-not $health) {
    throw ("This PC cannot reach $Server ($lastError). Open $Server/api/health in this PC's browser: " +
           "if that fails too, the server window was closed, the PC is asleep, or this network blocks " +
           "Cloudflare tunnels (try a phone hotspot). Then run the setup again.")
}
Info "OK: $($health.app) at $Server"

$gpuLines = @()
if ($SimulateGpus -eq 0) {
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try { $gpuLines = @(& nvidia-smi -L 2>$null) } catch { }
        foreach ($l in $gpuLines) { Info "Found GPU: $l" }
        if ($gpuLines.Count -eq 0) { Write-Warning "nvidia-smi is installed but lists no GPU." }
    } else {
        Write-Warning "nvidia-smi was not found. Install the NVIDIA driver (nvidia.com/drivers), or use -SimulateGpus N for testing."
    }
}

# ---- 1. Python -------------------------------------------------------------------
Step "Looking for Python"
$Python = Find-Python $Python
if (-not $Python -or ($Python -like "$env:SystemDrive\Users\*" -and -not $RunAsSystem -and -not $NoService)) {
    if (Install-PythonWithWinget) {
        $machine = Find-Python "" "3.10" "3.99"
        if ($machine) { $Python = $machine }
    }
}
if (-not $Python) { throw "Python 3.10 or newer was not found and could not be installed automatically. Install it from python.org (tick 'for all users') and run the setup again." }
Info "Using $Python (Python $(Get-PythonVersion $Python))"
Grant-PythonAccess $Python

# ---- 2. files and the agent's own virtual environment --------------------------------------
Step "Installing the agent into $InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
$existing = $null
if (-not $NoService) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2
        if ($existing.Principal.UserId -in @("SYSTEM", "NT AUTHORITY\SYSTEM")) { $RunAsSystem = $true }   # keep the earlier choice
    }
}
Copy-Item -Recurse -Force (Join-Path $Source "campusgpu_agent") $InstallDir
Copy-Item -Force (Join-Path $Source "requirements.txt") $InstallDir
$venv = Join-Path $InstallDir "venv"
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) { Run $Python @("-m", "venv", $venv) }
$vpy = Join-Path $venv "Scripts\python.exe"
Run $vpy @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
Run $vpy @("-m", "pip", "install", "--quiet", "-r", (Join-Path $InstallDir "requirements.txt"))

# ---- 3. optional: PyTorch + JupyterLab for the jobs ---------------------------------------------
if ($InstallMl -and -not $JobsPython) {
    Step "Setting up PyTorch and JupyterLab for the jobs in $MlDir (several GB, can take 10-20 minutes)"
    $mlPython = Find-Python "" "3.10" "3.12"
    if (-not $mlPython) {
        Install-PythonWithWinget | Out-Null
        $mlPython = Find-Python "" "3.10" "3.12"
    }
    if (-not $mlPython) {
        Write-Warning "No Python 3.10-3.12 found for PyTorch; skipping. Jobs will use the agent's Python (no PyTorch)."
    } else {
        Grant-PythonAccess $mlPython
        $mlPy = Join-Path $MlDir "Scripts\python.exe"
        if (-not (Test-Path $mlPy)) { Run $mlPython @("-m", "venv", $MlDir) }
        Run $mlPy @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
        Run $mlPy @("-m", "pip", "install", "--progress-bar", "off", "torch", "torchvision", "torchaudio", "--index-url", "https://download.pytorch.org/whl/$TorchIndex")
        Run $mlPy @("-m", "pip", "install", "--progress-bar", "off", "jupyterlab", "numpy", "pandas", "scikit-learn", "matplotlib")
        $check = & $mlPy -c "import torch; print('PyTorch', torch.__version__, '- CUDA available:', torch.cuda.is_available())"
        Info $check
        if ($gpuLines.Count -gt 0 -and "$check" -notlike "*True*") {
            Write-Warning "PyTorch cannot see the GPU. Update the NVIDIA driver, then run this setup again."
        }
        $JobsPython = $mlPy
        $grantMlDir = $true   # done in step 5, once the service account exists
    }
}

# ---- 4. enrol with the server ----------------------------------------------------------------
$config = Join-Path $DataDir "config.json"
# A saved identity is only reusable if it belongs to THIS server and this server still knows it.
# Otherwise (the site moved, or its data was wiped) the agent would sit there with "Unknown node token".
if ((Test-Path $config) -and $Code) {
    $stale = ""
    try {
        $old = Get-Content $config -Raw | ConvertFrom-Json
        if ("$($old.server)".TrimEnd("/") -ne "$Server".TrimEnd("/")) {
            $stale = "it was set up for $($old.server)"
        } else {
            try {
                Invoke-RestMethod -Uri "$($Server.TrimEnd('/'))/api/agent/whoami" -TimeoutSec 20 -UseBasicParsing `
                    -Headers @{ Authorization = "Bearer $($old.node_token)" } | Out-Null
            } catch {
                $resp = $_.Exception.Response
                if ($resp -and [int]$resp.StatusCode -eq 401) { $stale = "this server does not know it" }
            }
        }
    } catch { $stale = "the saved settings cannot be read" }
    if ($stale) {
        Step "The saved identity is out of date ($stale); enrolling again"
        Move-Item $config "$config.old" -Force
    }
}
if (-not (Test-Path $config)) {
    if (-not $Code) { throw "This PC is not enrolled yet: pass -Code (create one in the portal under Admin > Lab PCs)." }
    Step "Enrolling '$Name' with $Server"
    # Windows PowerShell 5.1 drops empty-string arguments when calling programs, so only pass what has a value.
    $regArgs = @("-m", "campusgpu_agent", "register", "--server", $Server, "--code", $Code,
                 "--runner", $Runner, "--home", $DataDir)
    if ($Name) { $regArgs += @("--name", $Name) }
    if ($Lab) { $regArgs += @("--lab", $Lab) }
    if ($JobsPython) { $regArgs += @("--python", $JobsPython) }
    if ($SimulateGpus -gt 0) { $regArgs += @("--simulate-gpus", "$SimulateGpus") }
    Push-Location $InstallDir
    try { & $vpy @regArgs; if ($LASTEXITCODE -ne 0) { throw "Enrollment failed (see the message above)." } }
    finally { Pop-Location }
} else {
    Step "Already enrolled ($config); keeping the existing identity"
    $setArgs = @("-m", "campusgpu_agent", "set-server", "--server", $Server, "--home", $DataDir)
    if ($JobsPython) { $setArgs += @("--python", $JobsPython) }
    Push-Location $InstallDir
    try { & $vpy @setArgs | Out-Null; if ($LASTEXITCODE -ne 0) { throw "Could not update the agent settings." } } finally { Pop-Location }
}

if ($NoService) {
    Step "Done (no background service was installed)"
    Write-Host "Run the agent in this window with:"
    Write-Host "  cd `"$InstallDir`"; & `"$vpy`" -m campusgpu_agent run --home `"$DataDir`"" -ForegroundColor Green
    return
}

# ---- 5. service account and permissions ------------------------------------------------------
$plain = $null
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
    # Like "net user /add": a member of Users (by SID, the group name is translated on non-English Windows).
    try { Add-LocalGroupMember -SID "S-1-5-32-545" -Member $Account -ErrorAction Stop } catch { }
    Grant-BatchLogon $Account
    if ($Runner -eq "docker") {
        try { Add-LocalGroupMember -Group "docker-users" -Member $Account -ErrorAction Stop } catch { }
    }
    & icacls $DataDir /grant "${Account}:(OI)(CI)M" /T /Q | Out-Null
    & icacls $InstallDir /grant "${Account}:(OI)(CI)RX" /T /Q | Out-Null
    if ($grantMlDir) { & icacls $MlDir /grant "${Account}:(OI)(CI)RX" /Q | Out-Null }
}

# ---- 6. scheduled task: start at boot, restart on failure ---------------------------------------
Step "Registering the '$TaskName' task"
$log = Join-Path $DataDir "agent.log"
$connectedBefore = 0
if (Test-Path $log) { $connectedBefore = @(Select-String -Path $log -Pattern "CONNECTED to the server" -SimpleMatch -ErrorAction SilentlyContinue).Count }
$action = New-ScheduledTaskAction -Execute $vpy -Argument "-m campusgpu_agent run --home `"$DataDir`"" -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew
if ($existing) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }
$taskStart = Get-Date
if ($RunAsSystem) {
    Write-Warning "Jobs will run as SYSTEM. Use this only for testing."
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $taskPrincipal | Out-Null
} else {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -User "$env:COMPUTERNAME\$Account" -Password $plain -RunLevel Limited | Out-Null
}
Start-ScheduledTask -TaskName $TaskName
$fallbackReason = ""
if (-not (Wait-TaskStarted $TaskName $taskStart)) {
    # Windows would not start the task as the separate account (seen on some PCs even with the batch
    # logon right). Do not give up: run the agent in the signed-in owner's own session instead, at every
    # sign-in, without a window. Jobs then run under the owner's (non-admin) token.
    $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
    $fallbackReason = "Windows did not start the background task as '$Account' (result 0x$(([uint32]$info.LastTaskResult).ToString('X')))."
    Write-Warning $fallbackReason
    $who = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    Step "Starting the agent in the session of $who instead"
    $pyw = Join-Path (Split-Path $vpy) "pythonw.exe"   # pythonw: no console window
    if (-not (Test-Path $pyw)) { $pyw = $vpy }
    $userAction = New-ScheduledTaskAction -Execute $pyw -Argument "-m campusgpu_agent run --home `"$DataDir`"" -WorkingDirectory $InstallDir
    $userTrigger = New-ScheduledTaskTrigger -AtLogOn -User $who
    $userPrincipal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
    & icacls $DataDir /grant "${who}:(OI)(CI)M" /T /Q | Out-Null
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    $taskStart = Get-Date
    Register-ScheduledTask -TaskName $TaskName -Action $userAction -Trigger $userTrigger -Settings $settings -Principal $userPrincipal | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    if (-not (Wait-TaskStarted $TaskName $taskStart 10)) { Write-Warning "The task did not start in your session either." }
}

# ---- 7. keep a laptop reachable ---------------------------------------------------------------------
if (-not $NoKeepAwake) {
    Step "Keeping this PC awake while plugged in (a sleeping PC cannot share its GPU)"
    try {
        & powercfg /change standby-timeout-ac 0 | Out-Null
        & powercfg /change hibernate-timeout-ac 0 | Out-Null
        & powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0 | Out-Null   # closing the lid does nothing on AC power
        & powercfg /setactive SCHEME_CURRENT | Out-Null
        Info "On AC power: never sleep, lid close does nothing. (Undo with: powercfg /change standby-timeout-ac 30)"
    } catch { Write-Warning "Could not change the power settings: $($_.Exception.Message)" }
}

# ---- 8. wait until the server hears from the agent ------------------------------------------------
Step "Waiting for the agent to connect"
$connected = $false
for ($i = 0; $i -lt 30 -and -not $connected; $i++) {
    Start-Sleep -Seconds 2
    if (Test-Path $log) {
        $now = @(Select-String -Path $log -Pattern "CONNECTED to the server" -SimpleMatch -ErrorAction SilentlyContinue).Count
        $connected = $now -gt $connectedBefore
    }
}
if ($connected) {
    Step "Done: this PC is now part of the GPU pool"
    if ($fallbackReason) {
        Write-Host "It starts automatically whenever $who signs in to Windows (not before)." -ForegroundColor Yellow
        Write-Host "Jobs run under that account, without administrator rights. Fine for your own laptop; on a lab PC ask IT why" -ForegroundColor Yellow
        Write-Host "Windows refused the separate '$Account' account: $fallbackReason" -ForegroundColor Yellow
    } else {
        Write-Host "It starts automatically after every reboot. Open the portal > GPU pool to see it."
    }
    Write-Host "Logs:    $log"
    Write-Host "Remove:  powershell -ExecutionPolicy Bypass -File uninstall_agent.ps1"
} else {
    Write-Warning "The agent did not connect within a minute. Last lines of the log:"
    if (Test-Path $log) { Get-Content $log -Tail 12 | ForEach-Object { Write-Host "    $_" } } else { Write-Host "    (no log file yet)" }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
    $hex = "0x" + ([uint32]$info.LastTaskResult).ToString("X")
    Write-Host "Task state: $((Get-ScheduledTask -TaskName $TaskName).State), last result: $hex (last run $($info.LastRunTime))"
    Write-Host "  0x8007052E / 0x80070569 = Windows refused to log the '$Account' account on (policy blocks batch logon)." -ForegroundColor Yellow
    Write-Host "  0x80070005 = the '$Account' account cannot read a folder.   0x1 = the agent crashed on start." -ForegroundColor Yellow
    Write-Host "To see the real error, run the agent in this window (press Ctrl+C to stop it):" -ForegroundColor Yellow
    Write-Host "  cd `"$InstallDir`"; & `"$vpy`" -m campusgpu_agent run --home `"$DataDir`"" -ForegroundColor Green
    Write-Host "To skip the separate account (testing only), run this setup again with -RunAsSystem." -ForegroundColor Yellow
    exit 2
}

<#
.SYNOPSIS
  Remove the CampusGPU agent from this lab PC. Run as Administrator.
  Add -KeepData to keep the enrollment (config.json) so a re-install reuses the same identity.
#>
param(
    [string]$InstallDir = "$env:ProgramFiles\CampusGPU",
    [string]$DataDir = "$env:ProgramData\CampusGPU",
    [switch]$KeepData
)
$ErrorActionPreference = "Stop"
$TaskName = "CampusGPU Agent"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed the scheduled task."
}
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'campusgpu_agent run' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
if (Get-LocalUser -Name "campusgpu" -ErrorAction SilentlyContinue) {
    Remove-LocalUser -Name "campusgpu"
    Write-Host "Removed the 'campusgpu' account."
}
if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir; Write-Host "Removed $InstallDir." }
if (-not $KeepData -and (Test-Path $DataDir)) { Remove-Item -Recurse -Force $DataDir; Write-Host "Removed $DataDir." }
Write-Host "CampusGPU agent uninstalled. Ask an admin to switch the lab PC off in the portal (Admin > Lab PCs)."

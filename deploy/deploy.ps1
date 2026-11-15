<#
.SYNOPSIS
  Put CampusGPU on your cloud server (first time) or update it (later), from this Windows laptop.

.EXAMPLE
  deploy\deploy.cmd azureuser@20.30.40.50 -AdminEmail you@gmail.com
.EXAMPLE
  deploy\deploy.cmd azureuser@20.30.40.50 -Domain campusgpu.eastus.cloudapp.azure.com -KeyFile C:\Users\me\Downloads\vm_key.pem

.NOTES
  Uses the ssh, scp and tar programs that come with Windows 10/11. The repository stays private:
  the code is copied straight to the server; the server never needs access to GitHub.
  Data on the server (database, results, HTTPS certificates, secrets) is kept on every update.
#>
param(
    [Parameter(Mandatory = $true, Position = 0)] [string]$Target,   # user@server-ip
    [string]$Domain = "",
    [string]$AdminEmail = "",
    [string]$KeyFile = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

foreach ($tool in "ssh", "scp", "tar") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "'$tool' was not found. On Windows 10/11: Settings > System > Optional features > add 'OpenSSH Client'."
    }
}
$sshOpts = @("-o", "StrictHostKeyChecking=accept-new")
if ($KeyFile) { $sshOpts += @("-i", $KeyFile) }

Write-Host "==> Packing the project" -ForegroundColor Cyan
$tgz = Join-Path $env:TEMP "campusgpu-deploy.tgz"
if (Test-Path $tgz) { Remove-Item $tgz -Force }
$exclude = @("--exclude=node_modules", "--exclude=web/dist", "--exclude=__pycache__", "--exclude=*.pyc",
             "--exclude=server/data", "--exclude=server/.env", "--exclude=deploy/.env", "--exclude=*.log", "--exclude=*.db")
& tar -czf $tgz @exclude -C $root Dockerfile .dockerignore agent server web deploy examples
if ($LASTEXITCODE -ne 0) { throw "Packing failed." }
Write-Host ("    {0:N1} MB" -f ((Get-Item $tgz).Length / 1MB))

Write-Host "==> Copying it to $Target" -ForegroundColor Cyan
& scp @sshOpts $tgz "${Target}:campusgpu-deploy.tgz"
if ($LASTEXITCODE -ne 0) { throw "Copying failed. Check the address, the user name and the key or password." }

Write-Host "==> Installing on the server (the first time takes 5-10 minutes)" -ForegroundColor Cyan
$setupArgs = ""
if ($Domain) { $setupArgs += " --domain '$Domain'" }
if ($AdminEmail) { $setupArgs += " --admin-email '$AdminEmail'" }
# Code folders are replaced; deploy/.env (secrets) and the Docker volumes (data) are kept.
$remote = "set -e; sudo mkdir -p /opt/campusgpu; " +
          "sudo rm -rf /opt/campusgpu/agent /opt/campusgpu/server /opt/campusgpu/web /opt/campusgpu/examples; " +
          "sudo tar -xzf ~/campusgpu-deploy.tgz -C /opt/campusgpu; rm -f ~/campusgpu-deploy.tgz; " +
          "sudo sed -i 's/\r$//' /opt/campusgpu/deploy/setup-server.sh; " +
          "sudo bash /opt/campusgpu/deploy/setup-server.sh$setupArgs"
& ssh @sshOpts -t $Target $remote
if ($LASTEXITCODE -ne 0) { throw "The setup on the server stopped with an error (see above)." }
Remove-Item $tgz -Force -ErrorAction SilentlyContinue

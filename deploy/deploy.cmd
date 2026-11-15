@echo off
rem CampusGPU: put the website on your cloud server, or update it.
rem   deploy\deploy.cmd azureuser@SERVER-IP -AdminEmail you@gmail.com
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy.ps1" %*

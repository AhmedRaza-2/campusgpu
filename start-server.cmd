@echo off
rem CampusGPU: start the test server with a public address. Double-click this file.
rem Options are passed on, e.g.  start-server.cmd --admin you@example.com --port 8080
setlocal
cd /d "%~dp0"
title CampusGPU server

if not exist ".venv\Scripts\python.exe" (
  echo First run: creating the Python environment ...
  where py >nul 2>&1 && (py -3 -m venv .venv) || (python -m venv .venv)
  if errorlevel 1 (
    echo Python 3.10 or newer is needed. Install it from python.org and run this file again.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, sqlalchemy, httpx" >nul 2>&1
if errorlevel 1 (
  echo Installing the server libraries ...
  ".venv\Scripts\python.exe" -m pip install --quiet -r server\requirements.txt
)

if not exist "web\dist\index.html" (
  where npm >nul 2>&1
  if errorlevel 1 (
    echo WARNING: the web portal is not built and Node.js is not installed, so the page will be empty.
    echo Install Node.js 18+ from nodejs.org, then run this file again.
  ) else (
    echo Building the web portal ...
    pushd web
    call npm install
    call npm run build
    popd
  )
)

".venv\Scripts\python.exe" server\launch.py --tunnel %*
echo.
pause

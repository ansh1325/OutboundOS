@echo off
title OutboundOS Daemon - One-Click Restart
cd /d "%~dp0"

echo ========================================================
echo   OutboundOS Daemon - Restart
echo ========================================================
echo [1/3] Stopping any existing daemon cleanly...
"%~dp0.venv\Scripts\pythonw.exe" "%~dp0run_daemon.pyw" --stop
"%~dp0.venv\Scripts\python.exe" -c "import time; time.sleep(2)"

echo [2/3] Clearing stop flag and starting daemon...
if exist "%~dp0logs\agent_stopped.flag" del /f /q "%~dp0logs\agent_stopped.flag" >nul 2>&1
if exist "%~dp0logs\daemon_start.lock" del /f /q "%~dp0logs\daemon_start.lock" >nul 2>&1
schtasks /Run /TN "GTM_Autonomous_Agent_Watchdog" >nul 2>&1
if errorlevel 1 (
    "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run_daemon.pyw" --start
)

echo [3/3] Waiting for OutboundOS server on http://localhost:8000 ...
"%~dp0.venv\Scripts\python.exe" -c "import time,urllib.request,sys; exec(\"for _ in range(45):\n try:\n  if urllib.request.urlopen('http://127.0.0.1:8000/api/scheduler/status',timeout=2).status==200: sys.exit(0)\n except Exception:\n  time.sleep(1)\nsys.exit(1)\")"

if errorlevel 1 (
    echo.
    echo [ERROR] Server did not respond within 45s. Check logs\agent_daemon.log
    pause
    exit /b 1
)

echo.
echo [OK] OutboundOS is live on http://localhost:8000
if not "%GTM_NO_BROWSER%"=="1" (
    start "" "http://localhost:8000/followups"
)
"%~dp0.venv\Scripts\python.exe" -c "import time; time.sleep(2)"
exit /b 0

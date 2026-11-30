@echo off
title GTM Autonomous Agent - One-Click Restart
cd /d "d:\radha can you buid it"

echo ========================================================
echo   Autonomous GTM Agent - One-Click Restart
echo ========================================================
echo [1/3] Stopping any existing daemon cleanly...
"d:\radha can you buid it\.venv\Scripts\pythonw.exe" "d:\radha can you buid it\run_daemon.pyw" --stop
"d:\radha can you buid it\.venv\Scripts\python.exe" -c "import time; time.sleep(2)"

echo [2/3] Clearing stop flag and starting Windows Watchdog...
if exist "d:\radha can you buid it\logs\agent_stopped.flag" del /f /q "d:\radha can you buid it\logs\agent_stopped.flag" >nul 2>&1
if exist "d:\radha can you buid it\logs\daemon_start.lock" del /f /q "d:\radha can you buid it\logs\daemon_start.lock" >nul 2>&1
schtasks /Run /TN "GTM_Autonomous_Agent_Watchdog" >nul 2>&1
if errorlevel 1 (
    "d:\radha can you buid it\.venv\Scripts\pythonw.exe" "d:\radha can you buid it\run_daemon.pyw" --start
)

echo [3/3] Waiting for GTM Agent server on http://localhost:8000 ...
"d:\radha can you buid it\.venv\Scripts\python.exe" -c "import time,urllib.request,sys; exec(\"for _ in range(45):\n try:\n  if urllib.request.urlopen('http://127.0.0.1:8000/api/scheduler/status',timeout=2).status==200: sys.exit(0)\n except Exception:\n  time.sleep(1)\nsys.exit(1)\")"

if errorlevel 1 (
    echo.
    echo [ERROR] Server did not respond within 45s. Check logs\agent_daemon.log
    pause
    exit /b 1
)

echo.
echo [OK] GTM Autonomous Agent is LIVE on http://localhost:8000
if exist "d:\radha can you buid it\scripts\promo_agent.py" (
    start "" /B "d:\radha can you buid it\.venv\Scripts\pythonw.exe" "d:\radha can you buid it\scripts\promo_agent.py" --daemon
)
if not "%GTM_NO_BROWSER%"=="1" (
    start "" "http://localhost:8000/followups"
)
"d:\radha can you buid it\.venv\Scripts\python.exe" -c "import time; time.sleep(2)"
exit /b 0

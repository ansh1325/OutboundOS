@echo off
cd /d "d:\radha can you buid it"
"d:\radha can you buid it\.venv\Scripts\pythonw.exe" "d:\radha can you buid it\run_daemon.pyw"
if exist "d:\radha can you buid it\scripts\promo_agent.py" (
    start "" /B "d:\radha can you buid it\.venv\Scripts\pythonw.exe" "d:\radha can you buid it\scripts\promo_agent.py" --daemon
)

@echo off
rem Start the firmware builder in WSL and open it in the browser. Ctrl+C stops it.
start "" /min cmd /c "timeout /t 3 >nul & start http://localhost:8765"
wsl --cd "%~dp0." -e python3 tools/webui/server.py
pause

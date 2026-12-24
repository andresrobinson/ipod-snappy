@echo off
where python >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Install it with:  winget install --exact --id Python.Python.3.14
  pause
  exit /b 1
)
python "%~dp0install.py" %*
pause

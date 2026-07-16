@echo off
setlocal

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [Error] Cannot find .venv\Scripts\python.exe
  echo.
  echo First-time setup is required. Run these commands in this folder:
  echo python -m venv .venv
  echo .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  echo .\.venv\Scripts\python.exe -m playwright install chromium
  echo.
  echo After setup, double-click this file again.
  echo.
  pause
  exit /b 1
)

".venv\Scripts\python.exe" "gui_app.py"

if errorlevel 1 (
  echo.
  echo [Error] GUI failed to start. Please check the message above.
  echo.
  pause
  exit /b %errorlevel%
)

endlocal

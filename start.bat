@echo off
cd /d "%~dp0"
title FreeLLM Router - keep this window open
if not exist venv\Scripts\activate.bat (
  echo First time? Double-click setup.bat first.
  pause
  exit /b 1
)
call venv\Scripts\activate.bat
python router.py serve
echo.
echo The router stopped. Press any key to close this window.
pause >nul

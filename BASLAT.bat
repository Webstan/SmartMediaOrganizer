@echo off
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 SmartMediaOrganizer.py
  if errorlevel 1 pause
  exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
  python SmartMediaOrganizer.py
  if errorlevel 1 pause
  exit /b
)
echo Python 3 bulunamadi. Python 3.10 veya daha yeni bir surum kurun.
pause

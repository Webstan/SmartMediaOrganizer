@echo off
cd /d "%~dp0"
echo Pillow ve NumPy paketleri kurulacak. Bu tek seferlik kurulum internet gerektirebilir.
echo Program sonraki calismalarinda internet kullanmaz.
choice /C EH /M "Kurulsun mu? E=Evet, H=Hayir"
if errorlevel 2 exit /b
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -m pip install Pillow numpy
  pause
  exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
  python -m pip install Pillow numpy
  pause
  exit /b
)
echo Python bulunamadi. Python 3.10 veya daha yeni bir surum kurun.
pause

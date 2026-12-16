@echo off
cd /d "%~dp0"
echo OpenCV, Pillow, NumPy ve resmi yuz modelleri kurulacak.
echo Bir defalik internet gerektirir. Fotograflariniz gonderilmez.
choice /C EH /M "Kurulumu baslatmak istiyor musunuz? E=Evet, H=Hayir"
if errorlevel 2 exit /b
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import cv2, PIL, numpy; assert hasattr(cv2,'FaceDetectorYN') and hasattr(cv2,'FaceRecognizerSF')" >nul 2>nul
  if errorlevel 1 py -3 -m pip install "opencv-python-headless>=4.10,<5" Pillow numpy
  if errorlevel 1 goto fail
  py -3 YuzModelKur.py
  if errorlevel 1 goto fail
  echo Kurulum tamamlandi.
  pause
  exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import cv2, PIL, numpy; assert hasattr(cv2,'FaceDetectorYN') and hasattr(cv2,'FaceRecognizerSF')" >nul 2>nul
  if errorlevel 1 python -m pip install "opencv-python-headless>=4.10,<5" Pillow numpy
  if errorlevel 1 goto fail
  python YuzModelKur.py
  if errorlevel 1 goto fail
  echo Kurulum tamamlandi.
  pause
  exit /b
)
echo Python 3 bulunamadi. Python 3.10 veya daha yeni surum kurun.
pause
exit /b 1
:fail
echo Kurulum basarisiz. Internet baglantisini ve Python kurulumunu kontrol edin.
pause
exit /b 1

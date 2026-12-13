@echo off
chcp 65001 >nul
title ClipMaster Studio
cd /d "%~dp0"
echo ============================================
echo   ClipMaster Studio - Local Server
echo ============================================
where python >nul 2>nul
if errorlevel 1 (
  echo Python paoa jayni. Age python.org theke Python 3.11+ install korun,
  echo install-er somoy "Add Python to PATH" tick din, tarpor abar try korun.
  pause
  exit /b 1
)
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo.
  echo FFmpeg PATH-e nei. Sobcheye sohoj upay: Docker Desktop use korun
  echo ^(README dekhun^), othoba ffmpeg.org theke FFmpeg download kore
  echo tar bin folder PATH-e jog korun.
  echo.
)
if not exist ".venv" (
  echo Prothombar setup hocche - ektu somoy lagbe...
  python -m venv .venv
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip
  pip install -r requirements.txt
) else (
  call .venv\Scripts\activate.bat
)
echo.
echo Server cholche: http://localhost:8000
echo Bondho korte ei window-te Ctrl+C chap din.
start "" http://localhost:8000
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause

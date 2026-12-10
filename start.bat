@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo 首次使用，请先运行 install.bat 安装依赖。
  pause
  exit /b 1
)
if "%~1"=="" (
  start "" ".venv\Scripts\pythonw.exe" desktop_app.py
  exit /b
)
".venv\Scripts\python.exe" launch.py %*
if errorlevel 1 pause

@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 goto failed
)
set BOSS_REQUIREMENTS=requirements.txt
if exist requirements.lock.txt set BOSS_REQUIREMENTS=requirements.lock.txt
".venv\Scripts\python.exe" -m pip install -r "%BOSS_REQUIREMENTS%"
if errorlevel 1 goto failed
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" goto installed
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" goto installed
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" goto installed
".venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 goto failed
:installed
echo 安装完成。双击 start.bat 启动。
pause
exit /b 0
:failed
echo 安装失败，请检查上方提示和网络连接。
pause
exit /b 1

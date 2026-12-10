@echo off
setlocal
cd /d "%~dp0"
set "DESKTOP_PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%DESKTOP_PYTHON%" (
    echo Run install.bat before building.
    exit /b 1
)
rem Keep unrelated command-line tools' CRT DLLs out of PyInstaller's DLL search.
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem"
"%DESKTOP_PYTHON%" -m pip install PyInstaller==6.22.3
if errorlevel 1 exit /b 1
"%DESKTOP_PYTHON%" -m PyInstaller --noconfirm --clean --onefile --windowed --name BossJobAssistant --icon "%CD%\assets\boss-assistant.ico" --workpath build\desktop --specpath build --distpath dist --paths interview --collect-data playwright --exclude-module tkinter desktop_app.py
exit /b %errorlevel%

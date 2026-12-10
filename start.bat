@echo off
cd /d "%~dp0"
netstat -ano | findstr ":7411 " | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 (
    echo PeelStudio is already running. Opening the browser.
    start "" "http://127.0.0.1:7411/"
    exit /b 0
)
if not exist "%~dp0pythonw_peelstudio.exe" call "%~dp0relink_launcher.bat"
if not exist "%~dp0pythonw_peelstudio.exe" exit /b 1
echo Starting PeelStudio. The browser opens when it is ready (about 20 seconds).
start "" "%~dp0pythonw_peelstudio.exe" "%~dp0launcher.py"
timeout /t 3 >nul

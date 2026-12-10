@echo off
cd /d "%~dp0"
taskkill /f /im pythonw_peelstudio.exe >nul 2>&1
echo PeelStudio stopped.
timeout /t 2 >nul

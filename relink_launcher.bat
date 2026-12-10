@echo off
rem Copy this computer's Python 3.12 pythonw.exe as pythonw_peelstudio.exe (own process name, own icon in Task Manager).
cd /d "%~dp0"
set "PYHOME="
for /f "usebackq delims=" %%P in (`py -3.12 -c "import sys;print(sys.base_prefix)" 2^>nul`) do set "PYHOME=%%P"
if not defined PYHOME for /f "usebackq delims=" %%P in (`python -c "import sys;print(sys.base_prefix if sys.version_info[:2]==(3,12) else '')" 2^>nul`) do set "PYHOME=%%P"
if not defined PYHOME (
    echo Python 3.12 was not found. Install it from https://www.python.org and run this file again.
    pause
    exit /b 1
)
if not exist "%PYHOME%\pythonw.exe" (
    echo pythonw.exe was not found in %PYHOME%
    pause
    exit /b 1
)
copy /y "%PYHOME%\pythonw.exe" "%~dp0pythonw_peelstudio.exe" >nul
copy /y "%PYHOME%\python312.dll" "%~dp0python312.dll" >nul
copy /y "%PYHOME%\python3.dll" "%~dp0python3.dll" >nul
(
    echo home = %PYHOME%
    echo include-system-site-packages = true
) > "%~dp0pyvenv.cfg"
echo Launcher files updated from %PYHOME%
timeout /t 2 >nul

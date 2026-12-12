@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
.venv\Scripts\python.exe orbit_update.py status
echo.
choice /c YNQ /m "Update automatically? Y = on, N = off, Q = leave as it is"
if errorlevel 3 exit /b 0
if errorlevel 2 goto off
.venv\Scripts\python.exe orbit_update.py on
pause
exit /b 0
:off
.venv\Scripts\python.exe orbit_update.py off
pause
exit /b 0
:missing
echo Run START.bat first.
pause
exit /b 1

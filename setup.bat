@echo off
rem Setup for Windows: double-click for the menu, or give an action: setup.bat build
cd /d "%~dp0"
set "CHECK=import sys,tkinter,venv; sys.exit(sys.version_info<(3,11))"
set "PY=python"
set "PYW=pythonw"
python -c "%CHECK%" >nul 2>&1 && goto :go
set "PY=py -3"
set "PYW=pyw -3"
py -3 -c "%CHECK%" >nul 2>&1 && goto :go
set "PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
set "PYW="%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe""
%PY% -c "%CHECK%" >nul 2>&1 && goto :go
echo Python 3.12 was not found. It is needed once, to set everything up.
choice /m "Install Python 3.12 now with winget"
if errorlevel 2 exit /b 1
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
%PY% -c "%CHECK%" >nul 2>&1 && goto :go
echo Python could not be installed. Get it from https://www.python.org/downloads/ and run this again.
pause
exit /b 1
:go
if "%~1"=="" (
    start "" %PYW% setup_app.py
    exit /b 0
)
%PY% setup_app.py %*

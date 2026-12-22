@echo off
setlocal
cd /d "%~dp0"
title Raid Builder
if not exist ".venv\Scripts\python.exe" (
    echo First launch: creating the local Python environment...
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 goto python_error
)
".venv\Scripts\python.exe" -c "import sys; print('Using Python '+sys.version.split()[0]); assert (3,11) <= sys.version_info[:2] <= (3,14)"
if errorlevel 1 goto python_error
".venv\Scripts\python.exe" -c "import tkinter"
if errorlevel 1 goto tkinter_error
".venv\Scripts\python.exe" -c "import ortools, tzdata, PIL; from cryptography.fernet import Fernet; assert ortools.__version__ == '9.15.6755'" >nul 2>nul
if errorlevel 1 (
    echo Installing the raid optimizer dependencies. Internet is required for this step.
    ".venv\Scripts\python.exe" -m pip install -r tools\requirements.txt
    if errorlevel 1 goto install_error
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0app\raid_gui.py"
exit /b 0
:python_error
echo.
echo Python environment setup failed. Python 3.11 through 3.14 are supported.
echo If Python is installed but the local environment is broken, delete the .venv folder in this app folder and try again.
pause
exit /b 1
:tkinter_error
echo.
echo Tkinter is missing from this Python installation. Modify the Python installation to include Tcl/Tk and try again.
pause
exit /b 1
:install_error
echo.
echo Dependency installation failed. See the pip error above; check your internet connection.
echo OR-Tools 9.15 supports standard 64-bit Windows Python 3.11-3.14.
pause
exit /b 1

@echo off
setlocal
cd /d "%~dp0"
title Build Raid Builder EXE
echo This builds a single Raid_Builder.exe that runs without Python.
echo It needs Python 3.11 to 3.14 and an internet connection on THIS computer only.
echo.
if not exist ".build-venv\Scripts\python.exe" (
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3 -m venv .build-venv
    ) else (
        python -m venv .build-venv
    )
    if errorlevel 1 goto python_error
)
".build-venv\Scripts\python.exe" -m pip install --upgrade pip
".build-venv\Scripts\python.exe" -m pip install -r tools\requirements.txt -r tools\requirements-build.txt
if errorlevel 1 goto install_error
echo.
echo Building. This takes a few minutes...
".build-venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --workpath build_exe --distpath dist tools\raid_builder.spec
if errorlevel 1 goto build_error
if not exist "dist\Raid_Builder.exe" goto build_error
echo.
echo Testing the finished program (it opens no window)...
if exist "dist\selftest_result.txt" del "dist\selftest_result.txt"
start /wait "" "dist\Raid_Builder.exe" --selftest
if exist "dist\selftest_result.txt" type "dist\selftest_result.txt"
echo.
findstr /c:"SELFTEST PASSED" "dist\selftest_result.txt" >nul 2>nul
if errorlevel 1 goto test_error
del "dist\selftest_result.txt" >nul 2>nul
echo.
echo Done. Your program is: %~dp0dist\Raid_Builder.exe
echo Copy that one file to each officer.
pause
exit /b 0
:python_error
echo.
echo Could not create the build environment. Install Python 3.11 to 3.14 from python.org
echo (tick "Add python.exe to PATH") and run this file again.
pause
exit /b 1
:install_error
echo.
echo Installing the build tools failed. Check the internet connection and try again.
pause
exit /b 1
:build_error
echo.
echo The build failed. Scroll up for the first error message.
pause
exit /b 1
:test_error
echo.
echo The program was built but its self-test failed. Do not distribute it.
pause
exit /b 1

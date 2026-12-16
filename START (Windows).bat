@echo off
title Employee Badge Generator
echo.
echo  Starting Badge Generator...
echo  This window must stay open while you use the app.
echo.

cd /d "%~dp0"

:: Check for Python in common locations
set PYTHON=
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PYTHON=%LOCALAPPDATA%\Programs\Python\Python313\python.exe
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PYTHON=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set PYTHON=%LOCALAPPDATA%\Programs\Python\Python311\python.exe
if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" set PYTHON=%LOCALAPPDATA%\Programs\Python\Python310\python.exe
if exist "%ProgramFiles%\Python313\python.exe" set PYTHON=%ProgramFiles%\Python313\python.exe
if exist "%ProgramFiles%\Python312\python.exe" set PYTHON=%ProgramFiles%\Python312\python.exe
if exist "%ProgramFiles%\Python311\python.exe" set PYTHON=%ProgramFiles%\Python311\python.exe
if exist "%ProgramFiles%\Python310\python.exe" set PYTHON=%ProgramFiles%\Python310\python.exe

if not "%PYTHON%"=="" goto :have_python

:: Check PATH
where python >nul 2>nul
if %errorlevel% equ 0 set PYTHON=python
if not "%PYTHON%"=="" goto :have_python

:: Download Python 3.12
echo  Python not found. Downloading Python 3.12 installer...
curl -L "https://www.python.org/ftp/python/3.12.9/python-3.12.9-amd64.exe" -o "%~dp0py_setup.exe"
if %errorlevel% neq 0 (
    echo  ERROR: Download failed. Please check your internet connection.
    pause
    exit /b 1
)
echo  Installing Python 3.12...
"%~dp0py_setup.exe" /passive InstallAllUsers=0 PrependPath=1 Include_test=0 SimpleInstall=1
del "%~dp0py_setup.exe" >nul 2>nul
set PYTHON=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
if not exist "%PYTHON%" (
    echo  ERROR: Python install failed. Please install from https://www.python.org/downloads/
    pause
    exit /b 1
)
echo  Python installed!

:have_python
echo  Using: %PYTHON%
echo.

:: Delegate everything else to a Python helper script (avoids cmd.exe complexity)
"%PYTHON%" "%~dp0setup_and_run.py"
if %errorlevel% neq 0 pause

@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
title TeleSkype 0.3.0 - Windows
set "PYTHONHOME="
set "PYTHONPATH="
set "BASE="
set "VENV=.teleskype-030"
set "RUN=%VENV%\Scripts\python.exe"
set "LOG=Startup.txt"
> "%LOG%" echo TeleSkype 0.3.0 - startup checks only
ver >>"%LOG%"
rem 6.1 and 6.2 require the legacy path. Unknown OS also defaults to 3.8.
set "MODERN="
ver | "%SystemRoot%\System32\findstr.exe" /L /C:"10.0." >nul && set "MODERN=1"
if defined MODERN call :find 311 3.11
if not defined BASE call :find 38 3.8
if not defined BASE goto need
echo Selected "%BASE%"
>>"%LOG%" echo Selected "%BASE%"
"%BASE%" -I -c "import sys; print(sys.version); sys.exit(0 if sys.version_info[:2]==tuple(map(int,sys.argv[1].split('.'))) else 1)" "%VERSION%" >>"%LOG%" 2>&1
if errorlevel 1 goto failed
"%BASE%" -I -c "import tkinter" >>"%LOG%" 2>&1
if errorlevel 1 goto notk
if /I "%~1"=="demo" goto demo
rem Always refresh the redirector with the selected base. Never run an old .venv.
"%BASE%" -I -m venv --without-pip "%VENV%" >>"%LOG%" 2>&1
if errorlevel 1 goto failed
"%RUN%" -I -c "import sys;print(sys.version);sys.exit(int(sys.prefix==sys.base_prefix))" >>"%LOG%" 2>&1
if errorlevel 1 goto failed
"%RUN%" -I -m pip --version >>"%LOG%" 2>&1
if not errorlevel 1 goto check
echo Preparing pip...
"%RUN%" -I -m ensurepip --upgrade >>"%LOG%" 2>&1
if errorlevel 1 goto failed
:check
"%RUN%" -I -c "import telethon,qrcode,PIL.Image; assert telethon.__version__=='1.45.0'" >nul 2>nul
if not errorlevel 1 goto run
echo Installing Telegram libraries. Internet connection required.
"%RUN%" -I -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto packages
"%RUN%" -I -c "import telethon,qrcode,PIL.Image;print(telethon.__version__)" >>"%LOG%" 2>&1
if errorlevel 1 goto failed
:run
>>"%LOG%" echo Runtime ready
if /I "%~1"=="setup" exit /b 0
echo Opening TeleSkype...
"%RUN%" -I client.py
if errorlevel 1 goto failed
exit /b 0

:find
set "VERSION=%~2"
set "DLL=python%~1.dll"
if defined TELESKYPE_PYTHON_DIR call :candidate "%TELESKYPE_PYTHON_DIR%"
call :candidate "%LocalAppData%\Programs\Python\Python%~1"
call :candidate "%ProgramFiles%\Python%~1"
call :candidate "%ProgramW6432%\Python%~1"
call :candidate "%SystemDrive%\Python%~1"
call :candidate "%LocalAppData%\Programs\Python\Python%~1-32"
call :candidate "%ProgramFiles(x86)%\Python%~1-32"
if defined BASE exit /b 0
for %%K in (HKCU HKLM) do for /f "tokens=2,*" %%A in ('reg.exe query "%%K\Software\Python\PythonCore\%~2\InstallPath" /ve 2^>nul') do if /i "%%A"=="REG_SZ" call :candidate "%%B"
exit /b 0

:candidate
if defined BASE exit /b 0
if not exist "%~1\%DLL%" exit /b 0
if not exist "%~1\Lib\venv\__init__.py" exit /b 0
if exist "%~1\python.exe" set "BASE=%~1\python.exe"
exit /b 0

:demo
"%BASE%" -I client.py
if errorlevel 1 goto failed
exit /b 0
:notk
echo Install Tcl/Tk via Python installer - Modify.
goto failed
:need
echo No compatible Python installation found. >>"%LOG%"
echo Python 3.8.10 is required on Windows 7. Other versions can stay installed.
echo Select Windows installer on python.org, install with pip, then run Start.cmd again.
echo For a custom location see README.md.
choice /C YN /M "Open the official Python 3.8.10 download page"
if errorlevel 2 exit /b 1
start "" "https://www.python.org/downloads/release/python-3810/"
exit /b 1
:packages
>>"%LOG%" echo Installation of packages failed.
echo Could not install packages. Check the pip output above.
:failed
echo Startup failed. See Startup.txt and README.md.
pause
exit /b 1

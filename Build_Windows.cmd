@echo off
setlocal
cd /d "%~dp0"
call Start.cmd setup
if errorlevel 1 exit /b 1
".aerotalk-040\Scripts\python.exe" -m pip install "pyinstaller>=6.11.1,<7"
if errorlevel 1 goto error
".aerotalk-040\Scripts\python.exe" -m PyInstaller --clean --noconfirm --onedir --console --hide-console hide-early --exclude-module setuptools --exclude-module pkg_resources --name AeroTalk --icon app.png --add-data "sleep.png;." --add-data "theme.json;." --add-data "dusk.png;." --collect-all telethon --collect-all qrcode client.py
if errorlevel 1 goto error
echo Keep the entire dist\AeroTalk folder together.
pause
exit /b 0
:error
echo Build failed. See README.md
pause
exit /b 1

@echo off
setlocal
cd /d "%~dp0"
call Start.cmd setup
if errorlevel 1 exit /b 1
".teleskype-030\Scripts\python.exe" -m pip install "pyinstaller==5.13.2"
if errorlevel 1 goto error
".teleskype-030\Scripts\python.exe" -m PyInstaller --clean --noconfirm --onedir --windowed --name TeleSkype --add-data "sleep.png;." --add-data "theme.json;." --add-data "dusk.png;." --collect-all telethon --collect-all qrcode client.py
if errorlevel 1 goto error
echo Keep the entire dist\TeleSkype folder together.
pause
exit /b 0
:error
echo Build failed. See README.md
pause
exit /b 1

@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Сборка Scematic.exe

if not exist ".venv\Scripts\python.exe" (
    echo Сначала запустите start.bat — он подготовит окружение.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m pip install pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --name Scematic ^
    --add-data "scematic\data;scematic\data" app.py

echo.
echo Готово: папка dist\Scematic\Scematic.exe
pause

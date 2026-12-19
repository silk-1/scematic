@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title scematic — постройка Minecraft по фото

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist ".venv\Scripts\python.exe" (
    echo Первый запуск: создаю окружение и ставлю numpy + pillow...
    %PY% -m venv .venv
    if errorlevel 1 goto :no_python
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto :pip_error
)

".venv\Scripts\python.exe" app.py
if errorlevel 1 pause
exit /b 0

:no_python
echo.
echo Не нашёл Python. Поставьте Python 3.9+ с https://www.python.org/downloads/
echo При установке галочка "Add python.exe to PATH" обязательна.
pause
exit /b 1

:pip_error
echo.
echo Не получилось поставить зависимости. Проверьте интернет и повторите.
pause
exit /b 1

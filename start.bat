@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title scematic — постройка Minecraft по фото

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

rem --- 1. окружение (создаётся один раз)
if not exist ".venv\Scripts\python.exe" (
    echo Первый запуск: создаю окружение...
    %PY% -m venv .venv
    if errorlevel 1 goto :no_python
)

rem --- 2. зависимости (проверяем и доставляем, если чего-то нет)
".venv\Scripts\python.exe" -c "import numpy, PIL" >nul 2>nul
if errorlevel 1 (
    echo Ставлю numpy и pillow, это займёт минуту...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto :pip_error
)

rem --- 3. запуск окна
".venv\Scripts\python.exe" app.py
if errorlevel 1 (
    echo.
    echo Программа закрылась с ошибкой. Скопируйте текст выше и покажите его.
    pause
)
exit /b 0

:no_python
echo.
echo Не нашёл Python.
echo 1^) Скачайте Python 3.10+ с https://www.python.org/downloads/
echo 2^) При установке ОБЯЗАТЕЛЬНО поставьте галочку "Add python.exe to PATH"
echo 3^) Запустите start.bat снова
pause
exit /b 1

:pip_error
echo.
echo Не получилось поставить numpy/pillow. Проверьте интернет и запустите снова.
pause
exit /b 1

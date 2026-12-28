@echo off
title Kechua Pipeline Manager V1

echo ==========================================
echo       KECHUA PIPELINE MANAGER V1
echo ==========================================
echo.

set "APP=%~dp0app\pipeline_manager.py"

echo ...


if errorlevel 1 (
    echo ERROR: Python was not found.
    pause
    exit /b 1
)

echo.


python -c "import PySide6; print('...')"

if errorlevel 1 (
    echo.
    echo ERROR: PySide6 is not available in this Python installation.
    echo Install using: python -m pip install PySide6
    pause
    exit /b 1
)

echo.
echo Launching Pipeline Manager...
echo.

python "%APP%"

if errorlevel 1 (
    echo.
    echo Pipeline Manager exited with an error.
    pause
)

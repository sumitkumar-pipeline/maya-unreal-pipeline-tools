@echo off
 title Kechua Pipeline Manager - Unreal Shot Build V1
 cd /d "%~dp0"
 echo ==========================================
 echo   KECHUA PIPELINE MANAGER - UNREAL BUILD
 echo ==========================================
 python --version
 if errorlevel 1 (echo ERROR: Python not found.& pause & exit /b 1)
 python -c "import PySide6; print('PySide6 detected')"
 if errorlevel 1 (echo ERROR: Install PySide6 using: python -m pip install PySide6& pause & exit /b 1)
 python "%~dp0app\unreal_shot_build.py"
 if errorlevel 1 (echo Application exited with an error.& pause)

@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Kechua Pipeline Manager - Movie Render (Module 03)

REM pushd, not cd /d: works even when launched over \\Kai-worker01\ttb\... (UNC)
pushd "%~dp0"
echo ==========================================
echo   KECHUA PIPELINE MANAGER - MOVIE RENDER
echo ==========================================
echo.

REM ---------------------------------------------------------------------------
REM Python discovery - NO LABELS, NO GOTO.
REM cmd.exe cannot reliably resolve ":labels" in a file with LF-only line endings,
REM so a label-based version failed on a freshly built machine.
REM
REM Accepts any interpreter that can "import PySide6" (the GUI's only need).
REM Sources, in order: KECHUA_PYTHON pin, known install paths, the REGISTRY
REM (catches unusual install locations), py.exe launcher, PATH.
REM
REM Pin one:    setx KECHUA_PYTHON "C:\path\to\python.exe"
REM Clear pin:  REG delete HKCU\Environment /v KECHUA_PYTHON /f
REM ---------------------------------------------------------------------------

set "PY="

if defined KECHUA_PYTHON (
    if exist "%KECHUA_PYTHON%" (
        "%KECHUA_PYTHON%" -c "import PySide6" >nul 2>&1
        if not errorlevel 1 set "PY=%KECHUA_PYTHON%"
        if not defined PY echo   [skip] "%KECHUA_PYTHON%" -- no PySide6
    ) else (
        echo   [skip] "%KECHUA_PYTHON%" -- KECHUA_PYTHON is set but that file does not exist
    )
)

if not defined PY for %%C in (
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "C:\Program Files\Python314\python.exe"
    "C:\Program Files\Python313\python.exe"
    "C:\Program Files\Python312\python.exe"
    "C:\Program Files\Python311\python.exe"
    "C:\Program Files\Python310\python.exe"
    "C:\Program Files (x86)\Python311\python.exe"
    "C:\Python314\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
) do (
    if not defined PY if exist "%%~C" (
        "%%~C" -c "import PySide6" >nul 2>&1
        if not errorlevel 1 (
            set "PY=%%~C"
            echo   [use ] %%~C
        ) else (
            echo   [skip] %%~C -- present, but has no PySide6
        )
    )
)

REM Registry: python.org writes InstallPath here for EVERY interpreter it
REM installed, per-user (HKCU) and machine-wide (HKLM), including 32-bit
REM under WOW6432Node. This is what finds a Python installed into a profile
REM other than the one running this .bat, or into an unusual folder.
if not defined PY for %%R in (HKCU HKLM) do (
    for %%V in (3.14 3.13 3.12 3.11 3.10 3.9) do (
        if not defined PY (
            for /f "tokens=2*" %%A in ('reg query "%%R\SOFTWARE\Python\PythonCore\%%V\InstallPath" /ve 2^>nul ^| findstr /i REG_SZ') do (
                if not defined PY if exist "%%B\python.exe" (
                    "%%B\python.exe" -c "import PySide6" >nul 2>&1
                    if not errorlevel 1 (
                        set "PY=%%B\python.exe"
                        echo   [use ] %%B\python.exe  -- from registry %%R %%V
                    )
                )
            )
        )
    )
)

REM py.exe launcher - registered even when python is not on PATH
if not defined PY for %%V in (3.14 3.13 3.12 3.11 3.10) do (
    if not defined PY (
        for /f "delims=" %%P in ('py -%%V -c "import sys;print(sys.executable)" 2^>nul') do (
            if not defined PY if exist "%%~P" (
                "%%~P" -c "import PySide6" >nul 2>&1
                if not errorlevel 1 set "PY=%%~P"
            )
        )
    )
)

REM whatever "python" resolves to on PATH. The Windows Store alias is a 0-byte
REM stub that imports nothing, so the PySide6 test skips it by itself.
if not defined PY for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY if exist "%%~P" (
        "%%~P" -c "import PySide6" >nul 2>&1
        if not errorlevel 1 set "PY=%%~P"
    )
)

if not defined PY (
    echo.
    echo ERROR: no Python interpreter with PySide6 was found on THIS machine.
    echo.
    echo   Looked at:
    echo     KECHUA_PYTHON pin, if set
    echo     LOCALAPPDATA\Programs\Python\Python310 .. 314  and  C:\Python310 .. 314
    echo     C:\Program Files\Python310 .. 314  and  Program Files ^(x86^)
    echo     the Python registry keys HKCU/HKLM SOFTWARE\Python\PythonCore
    echo     py -3.10 .. -3.14 launcher, and every python found on PATH
    echo.
    echo   Fix, either one:
    echo     - Install Python 3.11 or newer, 64-bit, from python.org:
    echo         https://www.python.org/downloads/windows/
    echo       Tick "Add python.exe to PATH", then run:
    echo         py -3.11 -m pip install PySide6
    echo.
    echo     - Or point this launcher at an interpreter that already exists:
    echo         setx KECHUA_PYTHON "C:\path\to\python.exe"
    echo       Close this window, open a new one, run the .bat again.
    echo.
    echo   Run Diagnose_Machine.bat in this folder: it writes a report to _diag\
    echo   that can be read from any machine on the network.
    echo.
    pause
    popd
    exit /b 1
)

echo Python      : %PY%
"%PY%" --version
"%PY%" -c "import PySide6; print('PySide6     :', PySide6.__version__)"
echo Starting Movie Render UI...
echo.

"%PY%" "%~dp0movie_render_ui.py"
if errorlevel 1 (
    echo.
    echo Application exited with an error. Read the message above.
    pause
)

popd
endlocal

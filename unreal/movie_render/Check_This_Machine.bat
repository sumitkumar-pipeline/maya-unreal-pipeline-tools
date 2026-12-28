@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Kechua Pipeline - machine readiness check

pushd "%~dp0"
set "FAILS=0"
echo ==========================================================
echo   MACHINE READINESS CHECK  -  %COMPUTERNAME%  /  %USERNAME%
echo ==========================================================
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

if defined PY (
    echo   PASS  Python + PySide6
    echo         %PY%
    "%PY%" -c "import PySide6; print('         PySide6', PySide6.__version__)"
) else (
    echo   FAIL  Python + PySide6   -- the Movie Render GUI cannot start
    echo         Install Python 3.11 from python.org, then:  py -3.11 -m pip install PySide6
    set /a FAILS+=1
)

if exist "C:\Program Files\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor-Cmd.exe" (
    echo   PASS  Unreal Engine 5.5
) else (
    echo   FAIL  Unreal Engine 5.5 is not at C:\Program Files\Epic Games\UE_5.5
    echo         Install 5.5.x from the Epic Games Launcher, or pass --engine-cmd explicitly
    set /a FAILS+=1
)

if exist "D:\TTBPOST\TTBPOST.uproject" (
    echo   PASS  Unreal project      D:\TTBPOST\TTBPOST.uproject
) else (
    echo   FAIL  D:\TTBPOST\TTBPOST.uproject not found
    echo         Map the share as drive D:   net use D: \\Kai-worker01\ttb /persistent:yes
    set /a FAILS+=1
)

if exist "D:\TTB\scenes\EP04\Animation\cache" (
    echo   PASS  Shot manifests       D:\TTB\scenes\EP04\Animation\cache
) else (
    echo   FAIL  D:\TTB\scenes\EP04\Animation\cache not found
    set /a FAILS+=1
)

for %%F in (movie_render_ui.py movie_batch_runner.py movie_render.py render_presets.json) do (
    if exist "%%F" (
        echo   PASS  tool file          %%F
    ) else (
        echo   FAIL  missing tool file  %%F  -- this folder is incomplete
        set /a FAILS+=1
    )
)

where ffprobe >nul 2>&1
if errorlevel 1 (
    echo   WARN  ffprobe not on PATH  -- rendering still works, media verification does not
) else (
    echo   PASS  ffprobe on PATH
)

echo.
echo ==========================================================
if %FAILS%==0 (
    echo   RESULT: READY.  0 failures.
    echo   Next: double-click Launch_Movie_Render.bat
) else (
    echo   RESULT: NOT READY.  %FAILS% failures - fix the FAIL lines above.
    echo   If a FAIL makes no sense, run Diagnose_Machine.bat and read _diag\
    echo   Full instructions: docs\INSTALL_NEW_MACHINE.md
)
echo ==========================================================
echo.
pause
popd
endlocal

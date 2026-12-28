@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Kechua Pipeline - machine diagnosis

REM Writes a full report into _diag\ next to this file. That folder lives on the
REM shared D: drive, so the report can be read from any machine on the network
REM without credentials. No labels, no goto, CRLF line endings.

pushd "%~dp0"
if not exist "_diag" mkdir "_diag"
set "OUT=_diag\%COMPUTERNAME%_%USERNAME%.txt"

echo KECHUA MACHINE DIAGNOSIS> "%OUT%"
echo =======================>> "%OUT%"
echo host        : %COMPUTERNAME%>> "%OUT%"
echo user        : %USERNAME%>> "%OUT%"
echo date        : %DATE% %TIME%>> "%OUT%"
echo LOCALAPPDATA: %LOCALAPPDATA%>> "%OUT%"
echo CD          : %CD%>> "%OUT%"
echo.>> "%OUT%"

echo --- PATH ------------------------------------------------------------------>> "%OUT%"
echo %PATH%>> "%OUT%"
echo.>> "%OUT%"

echo --- where python / py ------------------------------------------------------>> "%OUT%"
where python >> "%OUT%" 2>&1
where py     >> "%OUT%" 2>&1
where python3>> "%OUT%" 2>&1
echo.>> "%OUT%"

echo --- py launcher ------------------------------------------------------------>> "%OUT%"
py --list >> "%OUT%" 2>&1
py -0p    >> "%OUT%" 2>&1
echo.>> "%OUT%"

echo --- install folders ------------------------------------------------------->> "%OUT%"
if exist "%LOCALAPPDATA%\Programs\Python" dir /b "%LOCALAPPDATA%\Programs\Python" >> "%OUT%" 2>&1
if exist "C:\Program Files\Python*" for /d %%D in ("C:\Program Files\Python*") do echo   %%D>> "%OUT%"
if exist "C:\Program Files (x86)\Python*" for /d %%D in ("C:\Program Files (x86)\Python*") do echo   %%D>> "%OUT%"
if exist "C:\Python*" for /d %%D in ("C:\Python*") do echo   %%D>> "%OUT%"
echo.>> "%OUT%"

echo --- registry: every Python this system knows about ------------------------->> "%OUT%"
for %%R in (HKCU HKLM) do (
    for %%V in (3.14 3.13 3.12 3.11 3.10 3.9) do (
        for /f "tokens=2*" %%A in ('reg query "%%R\SOFTWARE\Python\PythonCore\%%V\InstallPath" /ve 2^>nul ^| findstr /i REG_SZ') do (
            echo   %%R %%V : %%B>> "%OUT%"
        )
        for /f "tokens=2*" %%A in ('reg query "%%R\SOFTWARE\WOW6432Node\Python\PythonCore\%%V\InstallPath" /ve 2^>nul ^| findstr /i REG_SZ') do (
            echo   %%R WOW6432 %%V : %%B>> "%OUT%"
        )
    )
)
echo.>> "%OUT%"

echo --- every python.exe found, tested for PySide6 ----------------------------->> "%OUT%"
for %%C in (
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "C:\Program Files\Python314\python.exe"
    "C:\Program Files\Python313\python.exe"
    "C:\Program Files\Python312\python.exe"
    "C:\Program Files\Python311\python.exe"
    "C:\Program Files (x86)\Python311\python.exe"
    "C:\Python314\python.exe"
    "C:\Python311\python.exe"
) do (
    if exist "%%~C" (
        echo   FOUND %%~C>> "%OUT%"
        "%%~C" -c "import PySide6" >nul 2>&1
        if errorlevel 1 (echo      PySide6 : NO>> "%OUT%") else (echo      PySide6 : YES>> "%OUT%")
        "%%~C" -V >> "%OUT%" 2>&1
        "%%~C" -m pip show PySide6 >> "%OUT%" 2>&1
        echo.>> "%OUT%"
    )
)
echo.>> "%OUT%"

echo --- Unreal / project / storage -------------------------------------------->> "%OUT%"
if exist "C:\Program Files\Epic Games" dir /b "C:\Program Files\Epic Games" >> "%OUT%" 2>&1
if exist "C:\Program Files\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor-Cmd.exe" (
    echo   UE_5.5 UnrealEditor-Cmd.exe : PRESENT>> "%OUT%"
) else (
    echo   UE_5.5 UnrealEditor-Cmd.exe : MISSING>> "%OUT%"
)
if exist "D:\TTBPOST\TTBPOST.uproject" (echo   project : PRESENT>> "%OUT%") else (echo   project : MISSING>> "%OUT%")
if exist "D:\TTB\scenes\EP04\Animation\cache" (echo   caches  : PRESENT>> "%OUT%") else (echo   caches  : MISSING>> "%OUT%")
echo.>> "%OUT%"

echo --- free space ------------------------------------------------------------>> "%OUT%"
dir /-c "%~d0\" | findstr /i "bytes free">> "%OUT%" 2>&1
echo DONE>> "%OUT%"

echo.
echo ==========================================================
echo   Report written to:
echo   %CD%\%OUT%
echo ==========================================================
echo.
type "%OUT%"
echo.
echo Send this path to the pipeline tech agent.
pause
popd
endlocal

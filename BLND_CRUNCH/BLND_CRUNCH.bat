@echo off
:: BLND//CRUNCH launcher
:: - Double-click: opens the app (or focuses the running one).
:: - Drag .blend files onto this .bat: adds them to the queue. If the app is already
::   running, files are handed to it - the running render is NOT killed anymore.
:: Delayed expansion is OFF on purpose: with it on, "!" in file names was eaten.
setlocal DisableDelayedExpansion
set "APP_DIR=%~dp0"
set "PY_EXE="

:: 1. Blender's bundled Python - Steam installs on drives C..H
for %%L in (C D E F G H) do (
    for /d %%V in ("%%L:\Program Files (x86)\Steam\steamapps\common\Blender\*") do (
        if exist "%%V\python\bin\python.exe" set "PY_EXE=%%V\python\bin\python.exe"
    )
    for /d %%V in ("%%L:\SteamLibrary\steamapps\common\Blender\*") do (
        if exist "%%V\python\bin\python.exe" set "PY_EXE=%%V\python\bin\python.exe"
    )
    for /d %%V in ("%%L:\Steam\steamapps\common\Blender\*") do (
        if exist "%%V\python\bin\python.exe" set "PY_EXE=%%V\python\bin\python.exe"
    )
)

:: 2. Blender's bundled Python - official installer
if not defined PY_EXE (
    for /d %%D in ("C:\Program Files\Blender Foundation\Blender*") do (
        for /d %%V in ("%%D\*") do (
            if exist "%%V\python\bin\python.exe" set "PY_EXE=%%V\python\bin\python.exe"
        )
    )
)

:: 3. System Python (py launcher first, "python" may be the Microsoft Store stub)
if not defined PY_EXE (
    where py >nul 2>&1 && set "PY_EXE=py"
)
if not defined PY_EXE (
    where python >nul 2>&1 && set "PY_EXE=python"
)
if not defined PY_EXE (
    echo [FATAL] No Python found. Install Blender or Python 3 and try again.
    pause
    exit /b 1
)

:: server.py checks for a running instance, starts the server if needed and
:: opens the window only after the server is really listening.
start "BLND_CRUNCH_SERVER" /min "%PY_EXE%" "%APP_DIR%server.py" %*

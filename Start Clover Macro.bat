@echo off
setlocal
title Clover Macro Launcher
cd /d "%~dp0"

if not exist "%~dp0clover_macro.py" (
    echo Can't find clover_macro.py. Keep it in the same folder as this launcher.
    pause
    exit /b 1
)

rem ---- find Python ----
set "PY="
set "PYW="
where py >nul 2>nul && (set "PY=py -3" & set "PYW=pyw -3")
if not defined PY (
    where python >nul 2>nul && (set "PY=python" & set "PYW=pythonw")
)
if not defined PY (
    echo Python 3 was not found.
    echo Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" during setup, then run this again.
    pause
    exit /b 1
)

rem ---- first run: install what the macro needs ----
%PY% -c "import mss, numpy, cv2, tkinter" >nul 2>nul
if errorlevel 1 (
    echo Installing required packages - first run only...
    %PY% -m pip install --upgrade mss numpy opencv-python
    if errorlevel 1 (
        echo.
        echo Install failed. Check your internet connection and try again.
        pause
        exit /b 1
    )
    %PY% -c "import mss, numpy, cv2, tkinter"
    if errorlevel 1 (
        echo.
        echo A package still can't be loaded. If the error mentions tkinter,
        echo reinstall Python and keep "tcl/tk and IDLE" ticked.
        pause
        exit /b 1
    )
)

rem ---- start the macro window without a console ----
start "" %PYW% "%~dp0clover_macro.py"
exit /b 0

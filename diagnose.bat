@echo off
REM ============================================================
REM  Job Application Tracker -- diagnose.bat
REM
REM  Dumps a comprehensive environment report to diagnose.txt next
REM  to this script.  Run this and send the file when reporting a
REM  startup problem -- it captures everything needed to figure out
REM  what's wrong without back-and-forth.
REM ============================================================

setlocal EnableExtensions
cd /d "%~dp0"
set "OUT=%~dp0diagnose.txt"

> "%OUT%" echo Job Application Tracker -- diagnostics
>>"%OUT%" echo Generated: %DATE% %TIME%
>>"%OUT%" echo Working dir: %CD%
>>"%OUT%" echo.

>>"%OUT%" echo ===== Windows version =====
ver >>"%OUT%" 2>&1
>>"%OUT%" echo.

>>"%OUT%" echo ===== Environment =====
>>"%OUT%" echo USERPROFILE=%USERPROFILE%
>>"%OUT%" echo LOCALAPPDATA=%LOCALAPPDATA%
>>"%OUT%" echo APPDATA=%APPDATA%
>>"%OUT%" echo TEMP=%TEMP%
>>"%OUT%" echo PROCESSOR_ARCHITECTURE=%PROCESSOR_ARCHITECTURE%
>>"%OUT%" echo.

>>"%OUT%" echo ===== Python on PATH =====
where py 2>&1 | findstr /R . >>"%OUT%"
where python 2>&1 | findstr /R . >>"%OUT%"
where pythonw 2>&1 | findstr /R . >>"%OUT%"
>>"%OUT%" echo.
where py >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    >>"%OUT%" echo --- py -3 --version ---
    py -3 --version >>"%OUT%" 2>&1
    >>"%OUT%" echo --- py -3 -c "import sys; print(sys.version, sys.executable)" ---
    py -3 -c "import sys; print(sys.version); print(sys.executable)" >>"%OUT%" 2>&1
)
where python >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    >>"%OUT%" echo --- python --version ---
    python --version >>"%OUT%" 2>&1
)
>>"%OUT%" echo.

>>"%OUT%" echo ===== Project files =====
dir /b *.py *.txt *.bat *.md 2>&1 >>"%OUT%"
>>"%OUT%" echo.

>>"%OUT%" echo ===== Virtual environment =====
if exist ".venv\Scripts\python.exe" (
    >>"%OUT%" echo .venv exists.
    >>"%OUT%" echo --- .venv\Scripts\python.exe --version ---
    .venv\Scripts\python.exe --version >>"%OUT%" 2>&1
    >>"%OUT%" echo --- .venv\Scripts\python.exe -m pip list ---
    .venv\Scripts\python.exe -m pip list >>"%OUT%" 2>&1
    >>"%OUT%" echo --- import test ---
    .venv\Scripts\python.exe -c "import sys; print('exec:', sys.executable); import PySide6; print('PySide6:', PySide6.__version__); from PySide6.QtCore import QLibraryInfo; print('Qt prefix:', QLibraryInfo.path(QLibraryInfo.PrefixPath)); print('Qt plugins:', QLibraryInfo.path(QLibraryInfo.PluginsPath))" >>"%OUT%" 2>&1
) else (
    >>"%OUT%" echo .venv NOT present.
)
>>"%OUT%" echo.

>>"%OUT%" echo ===== JobTracker AppData folder =====
set "JT=%LOCALAPPDATA%\JobTracker"
>>"%OUT%" echo Path: %JT%
if exist "%JT%" (
    >>"%OUT%" echo --- contents ---
    dir /a "%JT%" >>"%OUT%" 2>&1
    >>"%OUT%" echo.
    if exist "%JT%\last_started.txt" (
        >>"%OUT%" echo --- last_started.txt ---
        type "%JT%\last_started.txt" >>"%OUT%" 2>&1
        >>"%OUT%" echo.
    )
    if exist "%JT%\STARTUP_ERROR.txt" (
        >>"%OUT%" echo --- STARTUP_ERROR.txt ---
        type "%JT%\STARTUP_ERROR.txt" >>"%OUT%" 2>&1
        >>"%OUT%" echo.
    )
    if exist "%JT%\debug.log" (
        >>"%OUT%" echo --- debug.log (last 200 lines) ---
        powershell -NoProfile -Command "Get-Content -Tail 200 '%JT%\debug.log'" >>"%OUT%" 2>&1
        >>"%OUT%" echo.
    )
) else (
    >>"%OUT%" echo Folder does not exist.  The app has never written to AppData.
)
>>"%OUT%" echo.

>>"%OUT%" echo ===== install.log =====
if exist "%~dp0install.log" (
    type "%~dp0install.log" >>"%OUT%"
) else (
    >>"%OUT%" echo install.log not found -- install.bat hasn't been run.
)
>>"%OUT%" echo.
>>"%OUT%" echo ===== End of report =====

echo.
echo Diagnostics written to:
echo   %OUT%
echo.
echo Open it in Notepad and send the contents along with any bug report.
echo.
pause
endlocal

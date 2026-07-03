@echo off
REM ============================================================
REM  Job Application Tracker -- reset.bat
REM
REM  Wipes the virtual environment and the install / debug logs
REM  so the next run of install.bat starts from a clean slate.
REM  Does NOT touch the user's tracker.db (the actual app data).
REM ============================================================

setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo Job Application Tracker -- reset
echo.
echo This will delete:
echo   * .venv\                           ^(virtual environment^)
echo   * install.log                      ^(installer log^)
echo   * %%LOCALAPPDATA%%\JobTracker\debug.log
echo   * %%LOCALAPPDATA%%\JobTracker\debug.log.previous
echo   * %%LOCALAPPDATA%%\JobTracker\STARTUP_ERROR.txt
echo   * %%LOCALAPPDATA%%\JobTracker\last_started.txt
echo.
echo Your application data ^(tracker.db^) will be PRESERVED.
echo.
echo Press Ctrl+C to abort, or any key to continue.
pause >nul

if exist ".venv" (
    echo Deleting .venv ...
    rmdir /s /q .venv
    if exist ".venv" (
        echo Could not delete .venv -- a process is holding files open.
        echo Close any Python / IDE windows and try again.
        pause
        exit /b 1
    )
)

if exist "install.log" del install.log

set "JT=%LOCALAPPDATA%\JobTracker"
if exist "%JT%\debug.log"           del "%JT%\debug.log"
if exist "%JT%\debug.log.previous"  del "%JT%\debug.log.previous"
if exist "%JT%\STARTUP_ERROR.txt"   del "%JT%\STARTUP_ERROR.txt"
if exist "%JT%\last_started.txt"    del "%JT%\last_started.txt"

echo.
echo Reset complete.  Run  install.bat  to set up again.
echo.
pause
endlocal

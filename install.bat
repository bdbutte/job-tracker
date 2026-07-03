@echo off
REM ============================================================
REM  Job Application Tracker -- Installer / Launcher
REM
REM  v1.3 changes (broken-venv recovery):
REM    * Warns loudly when run from a OneDrive folder (OneDrive
REM      corrupts virtual environments via partial sync).
REM    * Tests an existing .venv and rebuilds it automatically if
REM      it can't run python.exe (the "system cannot execute the
REM      specified program" failure).
REM    * Creates the venv with --copies for maximum robustness
REM      against PyManager / Store-Python stub issues.
REM    * Verifies the new venv works before continuing.
REM
REM  Pass --debug to launch with python.exe (visible console).
REM ============================================================

setlocal EnableExtensions EnableDelayedExpansion

cd /d "%~dp0"

set "INSTALL_LOG=%~dp0install.log"
set "STARTUP_ERR=%LOCALAPPDATA%\JobTracker\STARTUP_ERROR.txt"

REM Reset install.log on each run.
> "%INSTALL_LOG%" echo Job Application Tracker -- install.bat
>>"%INSTALL_LOG%" echo Started: %DATE% %TIME%
>>"%INSTALL_LOG%" echo Working dir: %CD%
>>"%INSTALL_LOG%" echo Args: %*
>>"%INSTALL_LOG%" echo.

echo.
echo ============================================================
echo  Job Application Tracker -- Setup
echo ============================================================
echo  install.log: %INSTALL_LOG%
echo ============================================================
echo.

REM -----------------------------------------------------------------
REM  OneDrive check -- this folder being inside OneDrive is the #1
REM  cause of "venv works one minute, broken the next". Warn loudly.
REM -----------------------------------------------------------------
echo %CD% | findstr /I /C:"OneDrive" >nul
if %ERRORLEVEL% EQU 0 (
    echo [WARNING] You are running from inside a OneDrive folder:
    echo.
    echo   %CD%
    echo.
    echo OneDrive sync corrupts Python virtual environments. The fix
    echo is to MOVE this entire folder somewhere outside OneDrive,
    echo for example  C:\Tools\job_tracker  or  C:\dev\job_tracker.
    echo.
    echo Press Ctrl+C to abort and move it ^(strongly recommended^),
    echo or any other key to attempt the install anyway.
    pause >nul
    >>"%INSTALL_LOG%" echo [WARNING] Running from OneDrive path
    echo.
)

REM Honour --debug flag.
set "USE_DEBUG=0"
if /I "%~1"=="--debug" set "USE_DEBUG=1"
if defined DEBUG if not "%DEBUG%"=="0" set "USE_DEBUG=1"

REM -----------------------------------------------------------------
REM  Phase 1 -- Locate Python 3.10+
REM -----------------------------------------------------------------
echo === Phase 1: Locating Python interpreter ===
>>"%INSTALL_LOG%" echo === Phase 1: Locating Python interpreter ===

set "PYTHON_CMD="

where py >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if !ERRORLEVEL! EQU 0 (
        set "PYTHON_CMD=py -3"
    )
)

if not defined PYTHON_CMD (
    where python >nul 2>nul
    if !ERRORLEVEL! EQU 0 (
        python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
        if !ERRORLEVEL! EQU 0 (
            set "PYTHON_CMD=python"
        )
    )
)

if not defined PYTHON_CMD (
    echo [ERROR] Python 3.10 or newer was not found on this system.
    echo.
    echo   Install Python from https://www.python.org/downloads/
    echo   ^(NOT the Microsoft Store version^).
    echo   During install, tick "Add python.exe to PATH".
    pause
    exit /b 1
)

echo [OK] Found Python:
%PYTHON_CMD% --version
%PYTHON_CMD% --version >>"%INSTALL_LOG%" 2>&1
%PYTHON_CMD% -c "import sys; print('  Executable:', sys.executable)"
%PYTHON_CMD% -c "import sys; print('Executable:', sys.executable)" >>"%INSTALL_LOG%" 2>&1
echo.

REM -----------------------------------------------------------------
REM  Phase 2 -- Verify project files
REM -----------------------------------------------------------------
echo === Phase 2: Verifying project files ===
>>"%INSTALL_LOG%" echo === Phase 2: Verifying project files ===

set "MISSING="
for %%F in (main.py requirements.txt logger.py db.py main_window.py scanner.py researcher.py models.py) do (
    if not exist "%%F" set "MISSING=!MISSING! %%F"
)
if defined MISSING (
    echo [ERROR] Missing required file^(s^):%MISSING%
    pause
    exit /b 1
)
echo [OK] All required source files present.
echo.

REM -----------------------------------------------------------------
REM  Phase 3 -- Virtual environment (with broken-venv auto-recovery)
REM -----------------------------------------------------------------
echo === Phase 3: Setting up virtual environment ===
>>"%INSTALL_LOG%" echo === Phase 3: Setting up virtual environment ===

set "VENV_OK=0"

REM If a .venv exists, test that it actually works before trusting it.
if exist ".venv\Scripts\python.exe" (
    echo [..] Testing existing virtual environment ...
    ".venv\Scripts\python.exe" --version >>"%INSTALL_LOG%" 2>&1
    if !ERRORLEVEL! EQU 0 (
        echo [OK] Existing virtual environment works.
        set "VENV_OK=1"
    ) else (
        echo [WARN] Existing .venv is BROKEN -- "%CD%\.venv\Scripts\python.exe"
        echo        cannot be executed. Common causes:
        echo          * OneDrive sync corruption
        echo          * Python install manager ^(PyManager / Python 3.14+^)
        echo            stubs not resolving
        echo          * Microsoft Store Python stub leakage
        echo        Deleting the broken .venv and rebuilding ...
        >>"%INSTALL_LOG%" echo Existing venv broken; deleting.
        rmdir /s /q .venv >>"%INSTALL_LOG%" 2>&1
        REM Sometimes OneDrive holds files open briefly. Pause and retry once.
        if exist ".venv" (
            timeout /t 2 /nobreak >nul
            rmdir /s /q .venv >>"%INSTALL_LOG%" 2>&1
        )
        if exist ".venv" (
            echo [ERROR] Could not delete the broken .venv -- a process is
            echo         holding files open. Close any Python / IDE windows
            echo         and try again, or delete .venv manually.
            pause
            exit /b 1
        )
    )
)

if "%VENV_OK%"=="0" (
    echo [..] Creating virtual environment ^(--copies mode^) ...
    REM --copies makes a fully self-contained venv. This is the right
    REM choice when the parent Python is from PyManager / the Store /
    REM any other layout where the default symlink-based venv can fail.
    %PYTHON_CMD% -m venv --copies .venv >>"%INSTALL_LOG%" 2>&1
    if !ERRORLEVEL! NEQ 0 (
        echo [ERROR] Failed to create virtual environment. install.log says:
        echo.
        type "%INSTALL_LOG%"
        echo.
        call :show_recovery_help
        pause
        exit /b 1
    )

    REM Verify the venv actually works -- catches the case where venv
    REM creation "succeeds" but produces a non-runnable python.exe.
    echo [..] Verifying new virtual environment ...
    ".venv\Scripts\python.exe" --version >>"%INSTALL_LOG%" 2>&1
    if !ERRORLEVEL! NEQ 0 (
        echo [ERROR] The newly created venv is also broken!
        echo         .venv\Scripts\python.exe exists but cannot be executed.
        echo.
        call :show_recovery_help
        pause
        exit /b 1
    )

    echo [OK] Virtual environment created and verified:
    ".venv\Scripts\python.exe" --version
)
echo.

set "VENV_PYTHON=.venv\Scripts\python.exe"
set "VENV_PYTHONW=.venv\Scripts\pythonw.exe"

REM -----------------------------------------------------------------
REM  Phase 4 -- Dependencies
REM -----------------------------------------------------------------
echo === Phase 4: Dependencies ===
>>"%INSTALL_LOG%" echo === Phase 4: Dependencies ===

"%VENV_PYTHON%" -m pip install --quiet --upgrade pip >>"%INSTALL_LOG%" 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [WARN] Could not upgrade pip. Continuing.
)

set "NEED_INSTALL=0"
if not exist ".venv\.deps_installed" set "NEED_INSTALL=1"
if "%NEED_INSTALL%"=="0" (
    "%VENV_PYTHON%" -c "import os,sys; sys.exit(0 if os.path.getmtime('requirements.txt') > os.path.getmtime(r'.venv\.deps_installed') else 1)" >nul 2>nul
    if !ERRORLEVEL! EQU 0 set "NEED_INSTALL=1"
)

if "%NEED_INSTALL%"=="1" (
    echo [..] Installing dependencies ^(this may take a minute^) ...
    "%VENV_PYTHON%" -m pip install -r requirements.txt >>"%INSTALL_LOG%" 2>&1
    if !ERRORLEVEL! NEQ 0 (
        echo [ERROR] Dependency install failed. See install.log:
        type "%INSTALL_LOG%"
        pause
        exit /b 1
    )
    type nul > ".venv\.deps_installed"
    echo [OK] Dependencies installed.
) else (
    echo [OK] Dependencies up to date.
)
echo.

REM -----------------------------------------------------------------
REM  Phase 5 -- Pre-flight import test
REM -----------------------------------------------------------------
echo === Phase 5: Pre-flight import test ===
>>"%INSTALL_LOG%" echo === Phase 5: Pre-flight import test ===

set "PREFLIGHT_OUT=%TEMP%\jt_preflight_%RANDOM%.txt"
"%VENV_PYTHON%" -c "import sys; print('Python:', sys.version); import PySide6; print('PySide6:', PySide6.__version__); from PySide6.QtWidgets import QApplication; print('QtWidgets: ok'); import requests; print('requests:', requests.__version__); import bs4; print('beautifulsoup4: ok'); import docx; print('python-docx: ok'); print('All critical imports OK')" 1>"%PREFLIGHT_OUT%" 2>&1
set "PREFLIGHT_RC=%ERRORLEVEL%"

type "%PREFLIGHT_OUT%"
type "%PREFLIGHT_OUT%" >>"%INSTALL_LOG%"
del "%PREFLIGHT_OUT%" >nul 2>nul
echo.

if %PREFLIGHT_RC% NEQ 0 (
    echo [ERROR] Pre-flight import test FAILED with code %PREFLIGHT_RC%.
    echo.
    echo Common causes:
    echo   * Visual C++ Redistributable missing:
    echo       https://aka.ms/vs/17/release/vc_redist.x64.exe
    echo   * Antivirus quarantining a Qt DLL ^(check AV logs^)
    echo   * Corrupt venv -- run reset.bat then try again
    pause
    exit /b 1
)
echo [OK] Pre-flight imports passed.
echo.

REM -----------------------------------------------------------------
REM  Phase 6 -- Smoke test
REM -----------------------------------------------------------------
echo === Phase 6: Smoke test ^(offscreen startup^) ===
>>"%INSTALL_LOG%" echo === Phase 6: Smoke test ===

set "QT_QPA_PLATFORM=offscreen"
"%VENV_PYTHON%" main.py --smoke-test
set "SMOKE_RC=%ERRORLEVEL%"
set "QT_QPA_PLATFORM="

if %SMOKE_RC% NEQ 0 (
    echo.
    echo [ERROR] Smoke test failed with code %SMOKE_RC%.
    echo Detailed diagnostics:  %LOCALAPPDATA%\JobTracker\debug.log
    if exist "%STARTUP_ERR%" (
        echo.
        echo Startup error report:
        echo ----------------------------------------------------------
        type "%STARTUP_ERR%"
        echo ----------------------------------------------------------
    )
    pause
    exit /b 1
)
echo [OK] Smoke test passed.
echo.

REM Auto-enable debug mode after a previous crash so the user can watch.
if exist "%STARTUP_ERR%" (
    echo === Previous crash detected ===
    type "%STARTUP_ERR%"
    echo ----------------------------------------------------------
    echo Auto-enabling debug mode for this run.
    echo.
    set "USE_DEBUG=1"
)

REM -----------------------------------------------------------------
REM  Phase 7 -- Launch
REM -----------------------------------------------------------------
echo === Launching application ===
>>"%INSTALL_LOG%" echo === Launching (debug=%USE_DEBUG%) ===

if "%USE_DEBUG%"=="1" (
    echo  ^[debug mode^] Console will stay open.
    echo  Debug log:    %LOCALAPPDATA%\JobTracker\debug.log
    echo.
    "%VENV_PYTHON%" main.py
    set "RC=!ERRORLEVEL!"
    echo.
    echo Application exited with code !RC!.
    if exist "%STARTUP_ERR%" (
        echo *** A startup error was recorded ***
        type "%STARTUP_ERR%"
    )
    pause
) else (
    echo  Launching in detached mode ^(pythonw.exe^) ...
    echo  If the window doesn't appear, run:  install.bat --debug
    echo.
    start "" "%VENV_PYTHONW%" main.py
)

endlocal
exit /b 0


REM -----------------------------------------------------------------
REM  Recovery help text shown when venv creation truly fails.
REM -----------------------------------------------------------------
:show_recovery_help
echo.
echo --- Recovery steps -----------------------------------------
echo   1. Move this folder OUT of OneDrive if applicable.
echo   2. Run reset.bat to delete the broken .venv.
echo   3. If you installed Python via the Microsoft Store or via
echo      the new "Python install manager" ^(Python 3.14+^), install
echo      a regular Python from python.org instead:
echo         https://www.python.org/downloads/
echo      During install, tick "Add python.exe to PATH".
echo   4. Re-run install.bat.
echo ------------------------------------------------------------
goto :eof

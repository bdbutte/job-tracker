<!-- Copyright (c) 2026 Brian Butte. All rights reserved. -->

# Installation Guide

This document covers the **automated installer** (`install.bat`) for the
Job Application Tracker on Windows 11. Run it once to set everything up;
re-run it any time afterwards to launch the application.

If you'd rather install manually with `python -m venv` and `pip`, see
the *Installation* section of `README.md` or the design document.

## ⚠️ Two things that will break the installer

Read these first. They are by far the most common reasons the tool
fails to start on Windows 11 today.

### 1. Don't run from a OneDrive folder

If your project is in `C:\Users\<you>\OneDrive\...`, **move it out**.
For example to `C:\Tools\job_tracker`. OneDrive's file sync regularly
corrupts Python virtual environments mid-write — files appear to exist
but Windows reports *"the system cannot execute the specified program"*
when you try to run them. The installer detects OneDrive paths and
warns, but the only real fix is to relocate the folder.

### 2. Don't use the Microsoft Store / PyManager Python

Python 3.14 introduced a new "Python install manager" (PyManager) that
installs Pythons under `%LOCALAPPDATA%\Python\pythoncore-*`. The Store
also offers a Python build under `%LOCALAPPDATA%\Microsoft\WindowsApps`.
**Both produce broken virtual environments** in some configurations:
the venv's `python.exe` is created but can't be executed because its
stub-resolution logic doesn't work outside the parent install.

**Recommended:** install Python from
[python.org/downloads](https://www.python.org/downloads/) — the regular
installer, which puts Python under
`C:\Users\<you>\AppData\Local\Programs\Python\` (or `C:\Python3xx\`)
and produces venvs that just work.

The installer mitigates this by creating venvs with `--copies`
(self-contained, no stubs), but if your parent Python is broken enough
even that won't help.

## What `install.bat` does

In order, the script:

1. **Locates a usable Python interpreter.** It tries the `py -3` launcher
   first (Python 3.10 or newer), then falls back to `python` on `PATH`.
   If neither produces a sufficiently recent version, the script stops
   with a clear error pointing you at python.org.
2. **Confirms the project files are present.** It refuses to run if
   `requirements.txt` or `main.py` aren't in the same folder as
   `install.bat`.
3. **Creates a virtual environment** in a `.venv` subfolder, but only if
   one doesn't already exist. This keeps the tracker's dependencies
   isolated from the rest of your Python installation.
4. **Updates `pip`** inside that virtual environment.
5. **Installs the dependencies** listed in `requirements.txt` (PySide6,
   python-docx, requests, beautifulsoup4). After a successful install
   it drops a `.venv\.deps_installed` marker file. On future runs it
   skips the install step unless `requirements.txt` has been edited
   since that marker.
6. **Launches the application** using `pythonw.exe` so no console window
   lingers behind the GUI, and exits.

The whole thing is idempotent: re-running it is safe, and after the
first successful run subsequent runs typically take a second or two
before the GUI appears.

## Prerequisites

- **Windows 10 or 11.**
- **Python 3.10 or newer.** Install from
  [python.org/downloads](https://www.python.org/downloads/) or the
  Microsoft Store. If you use the python.org installer, tick
  **Add python.exe to PATH** on the first screen.
- **Internet access** during the first install (to download Python
  packages) and whenever you click *Research Companies* in the app.
  Day-to-day use of the tracker itself is fully offline.

## Step-by-step

1. **Get the source.** Unzip `job_tracker.zip` somewhere stable, for
   example `C:\Tools\job_tracker`. Avoid OneDrive / Dropbox folders —
   they sometimes interfere with virtual environments.
2. **Open the folder in File Explorer.** It should contain `main.py`,
   `install.bat`, `requirements.txt`, and the rest of the source files.
3. **Double-click `install.bat`.** A console window opens and prints its
   progress: locating Python, creating `.venv`, installing dependencies,
   then starting the app. The first run takes roughly 30–90 seconds
   depending on your internet speed; subsequent runs are nearly
   instant.
4. **The application window appears.** The console window closes on its
   own once the app has launched.

## Re-running and updates

- **Re-launching the app.** Double-click `install.bat` again. It will
  detect the existing virtual environment and skip straight to
  launching.
- **Updating dependencies.** If you edit `requirements.txt` (for
  example to bump a version), the next run of `install.bat` will see
  that the file is newer than the install marker and re-run `pip
  install`.
- **Forcing a clean reinstall.** Delete the `.venv` folder. The next
  run will recreate it from scratch.

## Creating a desktop shortcut

For one-click access:

1. Right-click `install.bat` → **Send to** → **Desktop (create shortcut)**.
2. Right-click the shortcut → **Properties** → **Change Icon…** and pick
   any icon you like (the default Windows icon is fine too).
3. Optional: rename the shortcut to "Job Application Tracker".

The shortcut launches the same script, which after the first install
just brings up the application.

## When something goes wrong on startup

The installer now does extensive diagnostics so silent failures should
be rare. Here's the complete order of evidence to check:

### Files that get created

| File | Created by | Tells you |
| --- | --- | --- |
| `install.log` (next to `install.bat`) | install.bat itself | What the installer did and what pip output. Catches failures *before* Python ever runs. |
| `%LOCALAPPDATA%\JobTracker\last_started.txt` | logger.py, very early | Proves Python at least *started* main.py and reached the logging setup. |
| `%LOCALAPPDATA%\JobTracker\debug.log` | logger.py | Detailed startup sequence with timestamps. Last line names the step that failed. |
| `%LOCALAPPDATA%\JobTracker\STARTUP_ERROR.txt` | excepthook | Only present when an unhandled exception occurred; contains the full traceback. |

### What to do when the GUI never appears

1. **Run `install.bat`** (without `--debug`). It now does a pre-flight
   import test with `python.exe` and a smoke test of `main.py
   --smoke-test` before launching. Any failure shows a real Python error
   in the visible console and pauses for you to read it.
2. **If that gets past the smoke test but the real GUI still doesn't
   appear**, run `install.bat --debug`. This launches with `python.exe`
   so the console stays open and any error is visible live.
3. **If `install.bat` exits before printing anything useful**, look at
   `install.log` next to it.
4. **For a complete environment dump**, double-click `diagnose.bat`. It
   writes `diagnose.txt` with Windows version, Python info, the venv's
   `pip list`, the chosen Qt plugin path, the contents of any startup
   logs, and so on. This is the file to send when reporting a problem.

### Common silent failures and their cures

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Pre-flight import test fails with `ImportError: DLL load failed` on PySide6 | Missing Microsoft Visual C++ Redistributable | Install [vc_redist.x64.exe](https://aka.ms/vs/17/release/vc_redist.x64.exe) and re-run |
| `pythonw.exe` exits with no output, no log file appears | Antivirus quarantining a Qt DLL | Check your AV's quarantine; whitelist the `.venv` folder |
| `last_started.txt` exists but `debug.log` doesn't | Filesystem error during `FileHandler` open | The logger now falls back to `<script>\logs\` and `%TEMP%\JobTracker\` — check those folders |
| `.venv\Scripts\python.exe` reports "the system cannot execute the specified program" | Broken venv — usually OneDrive corruption or PyManager / Store Python stub failure | Run **`reset.bat`**, then **`install.bat`**. If still broken, see the two warnings at the top of this file |
| Smoke test passes but real GUI still vanishes | Qt platform plugin issue specific to display configuration | Run `install.bat --debug` to see the actual error |
| `install.log` shows venv created but pre-flight test fails | Corrupted virtual environment | Run **`reset.bat`** then `install.bat` |

To see live console output (helpful when even the log file isn't being
written), run the app with `python.exe` instead of `pythonw.exe`:

```cmd
.venv\Scripts\python.exe main.py
```

Or, more simply, run `install.bat` with the `--debug` flag:

```cmd
install.bat --debug
```

This launches the app in a console that stays open, shows any output
live, and pauses on exit so you can read any error before the window
closes.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `Python 3.10 or newer was not found.` | Install Python from python.org; make sure to tick "Add python.exe to PATH". After installing, open a new Command Prompt and verify with `py -3 --version`. |
| `Failed to create the virtual environment.` | Your Python install may be missing the `venv` module. Reinstall Python from python.org (the embedded distributions and some Microsoft Store builds omit `venv`). |
| `Dependency installation failed.` on a corporate machine | Set the `HTTP_PROXY` and `HTTPS_PROXY` environment variables to your proxy URL and re-run `install.bat`. If your company uses a self-signed certificate, you may also need a `pip.ini` configured with `trusted-host`. |
| The console window flashes and disappears with no app. | Open a Command Prompt, `cd` into the project folder, and run `install.bat` from there. The window will stay open and any error message will be visible. |
| The GUI opens but shows "ImportError" or similar in a dialog. | The virtual environment may be partially installed. Delete `.venv` and re-run `install.bat`. |
| You want to start completely over. | Close the app, delete the `.venv` folder, and delete `%LOCALAPPDATA%\JobTracker\tracker.db`. The next run rebuilds both. |

## What's installed where

| Location | Purpose |
| --- | --- |
| `<project>\.venv\` | Isolated Python interpreter and the four package dependencies. Roughly 200 MB on disk (PySide6 is the bulk of it). Deleting this folder is always safe. |
| `<project>\.venv\.deps_installed` | Empty marker file. Its timestamp tells `install.bat` whether dependencies have been refreshed against the current `requirements.txt`. |
| `%LOCALAPPDATA%\JobTracker\tracker.db` | The application's SQLite database — your scanned applications, configured directories, and research data. Created on first launch. |

Nothing is installed system-wide. Uninstalling is a matter of deleting
the project folder and, optionally, the `JobTracker` folder under
`%LOCALAPPDATA%`.

---

_Copyright &copy; 2026 Brian Butte. All rights reserved._

# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Entry point for the Job Application Tracker.

Logging is set up *before* anything else so that any failure during the
startup sequence ends up in the debug log and a STARTUP_ERROR.txt
tombstone file. This is essential when the app is launched via
``pythonw.exe`` (the default), which discards stdout/stderr.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


# ---------------------------------------------------------------------------
#  Phase 0 -- bootstrap logging (no project imports, stdlib only)
# ---------------------------------------------------------------------------

def _emergency_tombstone(message: str) -> None:
    """Write a fallback error file when the proper logger can't be set up."""
    try:
        path = Path.home() / "AppData" / "Local" / "JobTracker"
        path.mkdir(parents=True, exist_ok=True)
        with open(path / "STARTUP_ERROR.txt", "w", encoding="utf-8") as f:
            f.write("Job Application Tracker — emergency error\n")
            f.write("=" * 60 + "\n")
            f.write(f"When:       {datetime.now().isoformat(timespec='seconds')}\n")
            f.write(f"Python:     {sys.version.splitlines()[0]}\n")
            f.write(f"Executable: {sys.executable}\n")
            f.write(f"Working dir: {os.getcwd()}\n\n")
            f.write(message)
    except Exception:
        pass


try:
    import logger  # local module, stdlib-only
    log_path = logger.setup_logging(verbose=True)
    log = logger.get_logger("main")
except Exception:                                       # pragma: no cover
    _emergency_tombstone(
        "Failed to set up logging:\n\n" + traceback.format_exc()
    )
    sys.stderr.write("FATAL: could not set up logging. See STARTUP_ERROR.txt\n")
    sys.exit(1)


# ---------------------------------------------------------------------------
#  Phase 1 -- environment dump (everything the user might need to diagnose)
# ---------------------------------------------------------------------------

log.info("=" * 60)
log.info("Job Application Tracker starting")
log.info("=" * 60)
log.info("logger VERSION:  %s", logger.VERSION)
log.info("Time:        %s", datetime.now().isoformat(timespec="seconds"))
log.info("Python:      %s", sys.version.splitlines()[0])
log.info("Executable:  %s", sys.executable)
log.info("Platform:    %s", sys.platform)
log.info("Working dir: %s", os.getcwd())
log.info("Script dir:  %s", os.path.dirname(os.path.abspath(__file__)))
log.info("Log file:    %s", log_path)
log.info("Argv:        %s", sys.argv)
log.debug("sys.path:    %s", sys.path)
log.debug("Environment HOME=%s, USERPROFILE=%s, LOCALAPPDATA=%s",
          os.environ.get("HOME"),
          os.environ.get("USERPROFILE"),
          os.environ.get("LOCALAPPDATA"))


SMOKE_TEST = "--smoke-test" in sys.argv
if SMOKE_TEST:
    log.info("SMOKE TEST MODE: will exercise startup and exit immediately")


# ---------------------------------------------------------------------------
#  Phase 2 -- main, wrapped in a top-level try/except for safety
# ---------------------------------------------------------------------------

def main() -> int:
    log.info("--- Importing PySide6 ---")
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6 import __version__ as pyside_version
        log.info("PySide6 imported (version %s)", pyside_version)
    except Exception:
        log.exception("Failed to import PySide6")
        raise

    log.info("--- Importing application modules ---")
    try:
        import db
        log.debug("Imported db")
        from main_window import MainWindow
        log.debug("Imported main_window")
        log.info("Application modules imported")
    except Exception:
        log.exception("Failed to import application modules")
        raise

    log.info("--- Initializing database ---")
    try:
        db.init_db()
        log.info("Database initialized at %s", db.get_db_path())
    except Exception:
        log.exception("Database initialization failed")
        raise

    # Auto-ghost stale applications. Done after init_db so the columns
    # are guaranteed to exist. Failures here aren't fatal -- they just
    # mean the user will see the rows in their active state until the
    # next launch.
    newly_ghosted: list = []
    try:
        newly_ghosted = db.auto_ghost_stale_applications()
        if newly_ghosted:
            log.info(
                "Auto-ghost pass: %d application(s) marked",
                len(newly_ghosted),
            )
    except Exception:
        log.exception("Auto-ghost pass failed; continuing")

    log.info("--- Reading debug setting from database ---")
    try:
        debug_enabled = db.get_debug_enabled()
        log.info("Debug-enabled setting: %s", debug_enabled)
        if not debug_enabled:
            logger.set_verbose(False)
    except Exception:
        log.exception(
            "Could not read debug setting; continuing in verbose mode"
        )

    log.info("--- Creating QApplication ---")
    try:
        app = QApplication(sys.argv)
        app.setApplicationName("Job Application Tracker")
        app.setOrganizationName("JobTracker")
        log.info("QApplication created")
    except Exception:
        log.exception("Failed to create QApplication")
        raise

    log.info("--- Applying stylesheet ---")
    try:
        # The stylesheet is applied to the QApplication so every widget
        # inherits it. Per-widget inline setStyleSheet() calls in the
        # codebase remain free to override individual properties.
        import styles
        app.setStyleSheet(styles.get_stylesheet())
        log.info("Stylesheet applied (%d chars)", len(styles.get_stylesheet()))
    except Exception:
        # A stylesheet failure is cosmetic, not fatal -- log and carry on.
        log.exception("Failed to apply stylesheet; continuing with Qt defaults")

    log.info("--- Creating main window ---")
    try:
        window = MainWindow()
        log.info("Main window created")
    except Exception:
        log.exception("Failed to create main window")
        raise

    if SMOKE_TEST:
        log.info("Smoke test passed -- everything constructed successfully")
        log.info("Exiting without showing window")
        return 0

    log.info("--- Showing main window ---")
    window.show()
    log.info("Main window shown; entering Qt event loop")

    # Surface the auto-ghost results once the window is up. Done via a
    # zero-delay singleShot so the window paints before the modal box
    # appears -- otherwise on slower machines the dialog can pop up in
    # front of a half-drawn UI, which feels alarming. Modal dialog by
    # design: this is information the user should acknowledge before
    # continuing, so it doesn't get lost behind other work.
    if newly_ghosted:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(
            0,
            lambda: _show_ghost_notice(window, newly_ghosted),
        )

    rc = app.exec()
    log.info("Qt event loop returned %d; exiting", rc)
    return rc


def _show_ghost_notice(parent, rows: list) -> None:
    """Show a modal listing newly-ghosted applications.

    Triggered once per startup. The dialog lists each row's company
    and job title (or just the company if title is missing) so the
    user can spot anything that got swept up incorrectly and undo it
    via the side panel.
    """
    # Imported locally because main.py defers all heavy imports to
    # the body of ``main()``. This helper runs from a QTimer
    # callback after ``main()`` has already imported db, but the
    # function lives at module scope where it can't see those names.
    import db
    from PySide6.QtWidgets import QMessageBox
    # Build the body. Bulleted plain text is more readable than HTML
    # in QMessageBox, which collapses whitespace; we use a simple
    # "- Company — Title" line per row.
    lines = []
    for r in rows:
        company = (r.get("company") or "?").strip() or "?"
        title = (r.get("job_title") or "").strip()
        if title:
            lines.append(f"  •  {company} — {title}")
        else:
            lines.append(f"  •  {company}")
    n = len(rows)
    threshold = db.get_ghost_threshold_days()
    body = (
        f"{n} application{'s' if n != 1 else ''} had no activity for "
        f"{threshold} days or more and {'were' if n != 1 else 'was'} "
        f"marked as Ghosted:\n\n"
        + "\n".join(lines)
        + "\n\n"
        "If any were ghosted in error, open that row's side panel "
        "and untick the Ghosted box. You can change the threshold "
        "in Settings → Ghost threshold."
    )
    box = QMessageBox(parent)
    box.setWindowTitle("Applications marked Ghosted")
    box.setIcon(QMessageBox.Information)
    box.setText(body)
    box.setStandardButtons(QMessageBox.Ok)
    box.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        # The excepthook will also catch this, but logging it explicitly
        # gives us a useful "Fatal error during startup" marker.
        log.critical("Fatal error during startup", exc_info=True)
        sys.exit(1)

# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Logging setup for the Job Application Tracker.

This module is intentionally stdlib-only and has no project dependencies, so
it can be imported and initialised before anything else that might fail.

Two log levels are in play:

* ``INFO`` — high-level startup and operation events. Always written.
* ``DEBUG`` — detailed per-record / per-file events. Written only when
  *verbose* mode is on (toggled from the Settings tab).

Any uncaught exception is captured by ``sys.excepthook`` and written to
both the main log and a separate ``STARTUP_ERROR.txt`` tombstone file in
the same folder, so the user can find it even if they didn't know the
debug log existed.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional


# Bumped every time the diagnostic plumbing changes. Logged at startup so
# we can confirm the user is actually running the latest code.
VERSION = "1.4.10"


# Module-level state so other modules can ask for the current log path.
_log_path: Optional[Path] = None
_log_dir: Optional[Path] = None
_file_handler: Optional[logging.Handler] = None
_verbose: bool = False


def _candidate_log_dirs() -> list[Path]:
    """Return possible log-dir locations in order of preference.

    Each is tried until one is writable. The fallbacks ensure we always end
    up with a working log file even on locked-down or unusual systems.
    """
    candidates: list[Path] = []

    # 1. %LOCALAPPDATA%\JobTracker  (the Windows-canonical location).
    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        candidates.append(Path(localappdata) / "JobTracker")

    # 2. ~/AppData/Local/JobTracker  (resolved from the user's home).
    try:
        candidates.append(Path.home() / "AppData" / "Local" / "JobTracker")
    except Exception:
        pass

    # 3. ~/.jobtracker  (cross-platform fallback).
    try:
        candidates.append(Path.home() / ".jobtracker")
    except Exception:
        pass

    # 4. <script dir>/logs  (always next to the app, easy for users to find).
    try:
        candidates.append(Path(__file__).resolve().parent / "logs")
    except Exception:
        pass

    # 5. <tempdir>/JobTracker  (last resort).
    candidates.append(Path(tempfile.gettempdir()) / "JobTracker")

    # Deduplicate while preserving order.
    seen: set[str] = set()
    unique: list[Path] = []
    for c in candidates:
        key = str(c)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def _is_writable(directory: Path) -> bool:
    """Check that we can actually write into ``directory``."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def get_log_dir() -> Path:
    """Return the folder where the debug log is written, creating it if needed.

    Caches the chosen directory after the first call.
    """
    global _log_dir
    if _log_dir is not None:
        return _log_dir
    for candidate in _candidate_log_dirs():
        if _is_writable(candidate):
            _log_dir = candidate
            return _log_dir
    # Should never reach here -- the temp-dir candidate is essentially
    # always writable -- but if it does, return it anyway so callers
    # don't blow up.
    _log_dir = Path(tempfile.gettempdir()) / "JobTracker"
    return _log_dir


def get_log_path() -> Path:
    """Return the path to the current debug log file."""
    return _log_path if _log_path is not None else get_log_dir() / "debug.log"


def get_error_path() -> Path:
    """Return the path to the startup-error tombstone file."""
    return get_log_dir() / "STARTUP_ERROR.txt"


def get_wire_log_path() -> Path:
    """Return the path to the wire-traffic log.

    The wire log is a verbose dump of every HTTP request/response and
    LLM prompt/completion that runs during research. It's only written
    when verbose debug mode is on. Lives next to ``debug.log``.
    """
    return get_log_dir() / "wire.log"


def wire_log(direction: str, **fields) -> None:
    """Append one entry to the wire log. No-op if verbose mode is off.

    ``direction`` is a short tag like ``REQUEST`` or ``RESPONSE``.
    ``fields`` are arbitrary key/value pairs; long string values are
    written on their own block so the file stays readable.

    The function is *defensive*: a failure here must never break the
    surrounding research call. Any error in this helper is silently
    swallowed.
    """
    try:
        # Only write the wire log when verbose mode is on. Toggling the
        # Settings checkbox flips the module-level _verbose flag through
        # set_verbose() so this takes effect immediately.
        if not _verbose:
            return
        path = get_wire_log_path()
        # Never include the API key in the wire log even if it was
        # passed accidentally. Strip any field whose name suggests it.
        sanitized = {}
        for k, v in fields.items():
            if any(s in k.lower() for s in ("api_key", "key", "token", "secret")):
                sanitized[k] = "<redacted>"
            else:
                sanitized[k] = v
        with path.open("a", encoding="utf-8") as f:
            ts = datetime.now().isoformat(timespec="seconds")
            f.write(f"==== {ts}  {direction} ====\n")
            for k, v in sanitized.items():
                if v is None:
                    continue
                text = str(v)
                if "\n" in text or len(text) > 200:
                    f.write(f"-- {k} --\n{text}\n")
                else:
                    f.write(f"{k}: {text}\n")
            f.write("\n")
    except Exception:
        # Wire logging is observation-only. Don't ever raise from here.
        pass


def _rotate_previous_log(path: Path) -> None:
    """Rename an existing log to ``debug.log.previous`` so we keep the last run."""
    if not path.exists():
        return
    previous = path.with_name(path.name + ".previous")
    try:
        if previous.exists():
            previous.unlink()
        path.rename(previous)
    except OSError:
        # If rotation fails (file locked, etc.) we'll just append to the existing
        # file rather than crashing.
        pass


def setup_logging(verbose: bool = True) -> Path:
    """Configure root logging.  Always safe to call; never raises.

    Returns the path of the active log file.
    """
    global _log_path, _file_handler

    log_dir = get_log_dir()
    _log_path = log_dir / "debug.log"

    # Drop a breadcrumb that records "Python made it this far" *before* we
    # try anything fancy. If even this fails we'll fall through to the
    # NullHandler branch below, but at minimum the file gives us proof of
    # life on disk.
    try:
        breadcrumb = log_dir / "last_started.txt"
        breadcrumb.write_text(
            f"Python {sys.version.splitlines()[0]}\n"
            f"Executable: {sys.executable}\n"
            f"Logger version: {VERSION}\n"
            f"Time: {datetime.now().isoformat(timespec='seconds')}\n"
            f"Log path: {_log_path}\n",
            encoding="utf-8",
        )
    except Exception:
        pass

    # Keep a copy of the previous run for comparison.
    _rotate_previous_log(_log_path)
    _rotate_previous_log(get_wire_log_path())

    # Clear any existing tombstone -- a successful start invalidates the last
    # crash report.
    try:
        err = get_error_path()
        if err.exists():
            err.unlink()
    except OSError:
        pass

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)-7s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        _file_handler = logging.FileHandler(str(_log_path), mode="w", encoding="utf-8")
        _file_handler.setFormatter(formatter)
    except OSError as exc:
        # Should be exceedingly rare (disk full / permission denied) but we
        # don't want logging setup itself to crash the app.  Fall back to a
        # NullHandler so calls into the logger become no-ops.
        sys.stderr.write(f"Could not open debug log {_log_path}: {exc}\n")
        _file_handler = logging.NullHandler()

    root = logging.getLogger()
    # Root level is always DEBUG; the handler's level is what controls
    # output, so toggling verbose mode is just a handler-level change.
    root.setLevel(logging.DEBUG)
    root.handlers = [_file_handler]

    # Mirror to stderr when we have a real one (i.e. running under
    # python.exe rather than pythonw.exe).  Harmless if stderr is None.
    if sys.stderr is not None and hasattr(sys.stderr, "write"):
        try:
            stream = logging.StreamHandler(sys.stderr)
            stream.setFormatter(formatter)
            stream.setLevel(logging.INFO)
            root.addHandler(stream)
        except Exception:
            pass

    set_verbose(verbose)
    _install_excepthook()

    # Log the version and chosen path immediately so it's the first
    # thing in the log -- proves we're running new code.
    boot = logging.getLogger("logger")
    boot.info("logger.py VERSION = %s", VERSION)
    boot.info("Log directory: %s", log_dir)
    boot.info("Log file:      %s", _log_path)

    return _log_path


def set_verbose(verbose: bool) -> None:
    """Switch the file handler between DEBUG (verbose) and INFO (quiet)."""
    global _verbose
    _verbose = bool(verbose)
    if _file_handler is None:
        return
    _file_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    logging.getLogger("logger").info(
        "Verbose debug logging is %s", "ENABLED" if verbose else "disabled"
    )


def _install_excepthook() -> None:
    """Make sure unhandled exceptions land in the log and STARTUP_ERROR.txt."""
    log = logging.getLogger("excepthook")

    def _handler(exc_type, exc_value, exc_tb):  # noqa: ANN001
        # Don't intercept Ctrl+C from the console.
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return

        log.critical(
            "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
        )

        # Also drop a plaintext tombstone right next to the database so even
        # users who don't know about the debug log can find it.
        try:
            with open(get_error_path(), "w", encoding="utf-8") as f:
                f.write("Job Application Tracker — startup / runtime error\n")
                f.write("=" * 60 + "\n")
                f.write(f"When:       {datetime.now().isoformat(timespec='seconds')}\n")
                f.write(f"Python:     {sys.version.splitlines()[0]}\n")
                f.write(f"Executable: {sys.executable}\n")
                f.write(f"Log file:   {get_log_path()}\n")
                f.write("\nTraceback:\n")
                traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
        except Exception:
            # Last-resort: nothing more we can do.
            pass

    sys.excepthook = _handler


def get_logger(name: str) -> logging.Logger:
    """Convenience wrapper so callers don't all import ``logging`` directly."""
    return logging.getLogger(name)

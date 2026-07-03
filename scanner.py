# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Directory scanning and filename parsing for the Job Application Tracker.

Recognised filename patterns (case-insensitive):

CV:
    "<initial> Doe CV - <job title> - <company>.docx"
    "Doe CV - <job title> - <company>.docx"
    "CV - <job title> - <company>.docx"
    (any leading "<word/space>* CV - ..." form works)

Cover Letter (same flexible prefix as CV):
    "<initial> Doe Cover Letter - <job title> - <company>.docx"
    "Cover Letter - <job title> - <company>.docx"
    "<initial> Doe CL - <job title> - <company>.docx"
    "CL - <job title> - <company>.docx"

Fit Assessment:
    "Fit Assessment - <job title> - <company>.docx"
    "Fit Assessment - <company>.docx"   (no job title)
"""
import re
import os
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict, Tuple, List

import db
import logger

log = logger.get_logger("scanner")


# Anything composed of word chars / whitespace before the type marker.
_PREFIX = r"^[\w\s]*?"

CV_PATTERN = re.compile(
    _PREFIX + r"\bCV\s*-\s*(.+?)\s*-\s*(.+?)\.(?:docx|doc)$",
    re.IGNORECASE,
)
CL_PATTERN = re.compile(
    _PREFIX + r"\b(?:Cover Letter|CL)\s*-\s*(.+?)\s*-\s*(.+?)\.(?:docx|doc)$",
    re.IGNORECASE,
)


def _parse_fit_assessment(filename: str) -> Optional[Dict]:
    """Handle the Fit Assessment patterns (with and without job title)."""
    base, dot, ext = filename.rpartition(".")
    if not dot or ext.lower() not in ("docx", "doc"):
        return None
    if not base.lower().lstrip().startswith("fit assessment"):
        return None

    # Strip "Fit Assessment" and any leading whitespace/dash that follows.
    rest = base.lstrip()[len("fit assessment"):].strip()
    if rest.startswith("-"):
        rest = rest[1:].strip()

    parts = [p.strip() for p in re.split(r"\s+-\s+", rest) if p.strip()]
    if len(parts) >= 2:
        # job title - company  (use the last as company, join the rest as title)
        return {
            "type": "fit_assessment",
            "job_title": " - ".join(parts[:-1]),
            "company": parts[-1],
        }
    if len(parts) == 1:
        return {"type": "fit_assessment", "job_title": None, "company": parts[0]}
    return None


def parse_filename(filename: str) -> Optional[Dict]:
    """Identify a filename's type, job title, and company.

    Returns ``None`` if the filename doesn't match any known pattern.
    """
    # Cover Letter is checked before CV: "Cover Letter" is a longer, more
    # specific marker, and "CL" can't be confused with "CV".
    m = CL_PATTERN.match(filename)
    if m:
        return {
            "type": "cover_letter",
            "job_title": m.group(1).strip(),
            "company": m.group(2).strip(),
        }

    m = CV_PATTERN.match(filename)
    if m:
        return {
            "type": "cv",
            "job_title": m.group(1).strip(),
            "company": m.group(2).strip(),
        }

    fa = _parse_fit_assessment(filename)
    if fa:
        return fa

    return None


def get_doc_creation_date(filepath: str) -> Optional[str]:
    """Return the document creation date as ISO-8601, or ``None``.

    Tries the .docx core-properties metadata first (the actual document
    creation date as recorded by Word), then falls back to the file system's
    creation time.
    """
    # Try docx metadata.
    try:
        from docx import Document  # type: ignore
        doc = Document(filepath)
        created = doc.core_properties.created
        if created:
            log.debug("Read created=%s from docx metadata of %s", created, filepath)
            return created.isoformat()
    except Exception as exc:
        log.debug("Could not read docx metadata for %s: %s", filepath, exc)

    # File-system creation time (Windows reports real ctime here).
    try:
        ctime = os.path.getctime(filepath)
        result = datetime.fromtimestamp(ctime).isoformat()
        log.debug("Falling back to filesystem ctime for %s: %s", filepath, result)
        return result
    except Exception as exc:
        log.debug("Could not read filesystem ctime for %s: %s", filepath, exc)
        return None


def find_file_by_basename(
    basename: str,
    directories: Optional[List[str]] = None,
) -> List[str]:
    """Walk the configured scan directories looking for a file by name.

    Used by the artifact-relink flow: when a stored ``cv_path`` /
    ``cover_letter_path`` / ``fit_assessment_path`` no longer points
    at an existing file, this hunts for a file with the same exact
    basename (extension included) anywhere under the configured
    scan roots. Returns *all* matches as absolute paths in os.walk
    order, so the caller can decide whether one match is unambiguous
    or whether the user should be told there are duplicates.

    ``directories`` defaults to ``db.get_directories()``; pass an
    explicit list for tests.

    Returns an empty list when no match is found, or when no scan
    directories are configured. Never raises -- a missing root just
    logs and is skipped.
    """
    if not basename:
        return []
    if directories is None:
        directories = db.get_directories()
    if not directories:
        log.info("Relink lookup for %r skipped: no scan directories configured",
                 basename)
        return []
    target = basename.lower()
    hits: List[str] = []
    for root in directories:
        if not root or not os.path.isdir(root):
            log.debug("Relink lookup: skipping missing root %r", root)
            continue
        try:
            for dirpath, _dirnames, filenames in os.walk(root):
                for name in filenames:
                    # Case-insensitive match because Windows users
                    # routinely produce mixed-case paths and the
                    # filesystem itself doesn't care -- this code
                    # also runs on Windows.
                    if name.lower() == target:
                        hits.append(os.path.join(dirpath, name))
        except OSError as exc:
            log.warning("Relink walk of %r failed: %s", root, exc)
    log.info("Relink lookup for %r: %d hit(s)", basename, len(hits))
    return hits


# ---- Broken-link recovery -----------------------------------------------
#
# The shared helper used by both UI entry points (Applications table
# double-click and side-panel Details link). Returns a structured
# result so the caller can build the right message and decide whether
# to open the file. Stays free of Qt imports so it can be unit-tested
# without a QApplication.

class RelinkResult:
    """Outcome of attempting to recover a stale artifact path.

    Attributes:
      status -- one of:
          "exists"        original path is still valid, no relink needed
          "relinked"      original was missing but exactly one match found
          "ambiguous"     multiple matches found; the first was picked
          "not_found"     no match anywhere under the scan roots
          "no_roots"      no scan directories are configured, can't search
      path -- the resolved path to open (None when status == "not_found"
              or "no_roots")
      original -- the original (broken) path
      all_hits -- every match found (informational, useful for
                  "ambiguous" reporting)
    """

    __slots__ = ("status", "path", "original", "all_hits")

    def __init__(self, status: str, path: Optional[str],
                 original: str, all_hits: List[str]):
        self.status = status
        self.path = path
        self.original = original
        self.all_hits = all_hits


def resolve_artifact_path(
    original: Optional[str],
    directories: Optional[List[str]] = None,
) -> RelinkResult:
    """Check that an artifact path is openable; if not, try to recover.

    "Recover" means: walk the scan roots looking for a file with the
    same basename. Returns a :class:`RelinkResult` describing what
    happened. The caller decides whether to:
      * persist the recovered path back to the database
      * actually open the file
      * tell the user what was done

    Doesn't write to the DB itself -- the DB write is the caller's
    job because the caller knows which row and which column. Doesn't
    open the file either, same reason.

    Edge cases handled here so callers don't have to repeat them:
      * empty/None ``original`` -> status="not_found", since "" is
        not openable and not searchable
      * scan-root list is empty -> status="no_roots"
      * file at ``original`` already exists -> status="exists",
        path=original, no search happens (fast path)
    """
    if not original:
        return RelinkResult("not_found", None, original or "", [])
    if os.path.exists(original):
        return RelinkResult("exists", original, original, [])
    # Fall through: search.
    basename = os.path.basename(original)
    if directories is None:
        directories = db.get_directories()
    if not directories:
        return RelinkResult("no_roots", None, original, [])
    hits = find_file_by_basename(basename, directories=directories)
    if not hits:
        return RelinkResult("not_found", None, original, [])
    if len(hits) == 1:
        return RelinkResult("relinked", hits[0], original, hits)
    return RelinkResult("ambiguous", hits[0], original, hits)


def scan_directories(directories: List[str]) -> Tuple[int, int, int]:
    """Scan all configured directories for documents.

    Returns ``(processed, skipped, unrecognised)`` where:
      * processed   -- new or modified files that were parsed and stored
      * skipped     -- files unchanged since the last scan
      * unrecognised -- new files whose name didn't match any pattern
    """
    log.info("scan_directories called with %d director(y/ies)", len(directories))
    processed = 0
    skipped = 0
    unrecognised = 0

    for dir_path in directories:
        log.info("Scanning %s", dir_path)
        p = Path(dir_path)
        if not p.exists() or not p.is_dir():
            log.warning("Directory does not exist or is not a folder: %s", dir_path)
            continue

        for filepath in p.rglob("*"):
            if not filepath.is_file():
                continue
            if filepath.name.startswith("~$"):  # Word lock files
                log.debug("Skipping Word lock file %s", filepath)
                continue
            if filepath.suffix.lower() not in (".docx", ".doc"):
                continue

            full_path = str(filepath.resolve())
            try:
                stat = filepath.stat()
                mtime = stat.st_mtime
                size = stat.st_size
            except OSError as exc:
                log.warning("Could not stat %s: %s", full_path, exc)
                continue

            if db.is_file_scanned(full_path, mtime, size):
                log.debug("Already scanned (unchanged): %s", full_path)
                skipped += 1
                continue

            parsed = parse_filename(filepath.name)
            if parsed is None:
                # Cache the file as scanned so we don't re-evaluate it.
                log.debug("Filename did not match any pattern: %s", filepath.name)
                db.mark_file_scanned(full_path, mtime, size)
                unrecognised += 1
                continue

            log.debug("Parsed %s -> %s", filepath.name, parsed)
            created = get_doc_creation_date(full_path)
            db.upsert_document(
                parsed["company"],
                parsed.get("job_title"),
                parsed["type"],
                full_path,
                created,
            )
            db.mark_file_scanned(full_path, mtime, size)
            processed += 1

    log.info(
        "scan_directories complete: processed=%d, skipped=%d, unrecognised=%d",
        processed, skipped, unrecognised,
    )
    return processed, skipped, unrecognised

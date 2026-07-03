# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Resume document management.

A resume here is just a name + source path + the document's plain-text
content. The user can keep more than one (different roles call for
different versions); each row is independent.

Supported import formats:
  * .docx   -- via python-docx (already a dependency)
  * .pdf    -- via pypdf
  * .txt    -- read as UTF-8 (with a latin-1 fallback)
  * .md     -- read as text, treated the same as .txt
  * .doc    -- legacy Word, only if user converts first; we error out
              with a clear message
  * Google Docs URL -- via the public export endpoint, only works for
                      docs shared as "Anyone with the link". The user
                      pastes the URL and we fetch it as plain text.

Imports always extract plain text. The user can then edit that text
freely on the Resume tab; the original file path is remembered for
reference but the canonical content lives in the database.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import db
import logger

log = logger.get_logger("resumes")


# ============================================================
# File parsing
# ============================================================

# Maps lowercase suffix -> short label we store in the DB.
SUPPORTED_FORMATS = {
    ".docx": "docx",
    ".pdf":  "pdf",
    ".txt":  "txt",
    ".md":   "md",
    ".markdown": "md",
}


def _read_text_file(path: Path) -> str:
    """Read a plain-text file with a sensible encoding fallback."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Fall back to latin-1 which can decode any byte sequence.
        # Slightly wrong characters are preferable to a hard failure.
        return path.read_text(encoding="latin-1")


def _read_docx(path: Path) -> str:
    try:
        from docx import Document  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "python-docx is not installed. Re-run install.bat."
        ) from exc
    try:
        doc = Document(str(path))
    except Exception as exc:
        raise RuntimeError(f"Could not open {path.name}: {exc}") from exc
    paragraphs = [p.text for p in doc.paragraphs]
    # Also pull text out of any tables, which resumes commonly use for
    # contact-info layout.
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                paragraphs.append("  ".join(cells))
    # Normalise: drop trailing whitespace per paragraph and collapse
    # consecutive blank lines into one.
    cleaned: List[str] = []
    last_blank = False
    for raw in paragraphs:
        line = raw.rstrip()
        if not line:
            if last_blank:
                continue
            last_blank = True
        else:
            last_blank = False
        cleaned.append(line)
    return "\n".join(cleaned).strip() + "\n"


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "pypdf is not installed. Re-run install.bat to update "
            "dependencies."
        ) from exc
    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise RuntimeError(f"Could not open {path.name}: {exc}") from exc
    pages_text: List[str] = []
    for i, page in enumerate(reader.pages):
        try:
            pages_text.append(page.extract_text() or "")
        except Exception:
            log.warning("Failed to extract text from page %d of %s", i + 1, path.name)
    text = "\n\n".join(p.strip() for p in pages_text if p.strip())
    if not text.strip():
        raise RuntimeError(
            f"No extractable text in {path.name}. The PDF may be a "
            "scanned image; try opening it in a PDF reader and saving "
            "as Word or plain text first."
        )
    return text + "\n"


def parse_resume_file(path: str) -> Dict[str, str]:
    """Parse a resume file and return ``{format, content}``.

    Raises :class:`ValueError` for unsupported extensions and
    :class:`RuntimeError` for parser failures.
    """
    p = Path(path)
    suffix = p.suffix.lower()
    log.info("Parsing resume file %s (suffix=%s)", p.name, suffix)
    if suffix == ".doc":
        # We deliberately don't bundle a .doc -> .docx converter.
        raise ValueError(
            "Legacy .doc files aren't supported. Open the file in "
            "Microsoft Word and save it as .docx, then import that."
        )
    if suffix == ".gdoc":
        raise ValueError(
            "Google Docs .gdoc files are pointers, not real documents. "
            "In Google Docs use File -> Download and pick Word, PDF, or "
            "Plain Text, then import the downloaded file."
        )
    if suffix not in SUPPORTED_FORMATS:
        raise ValueError(
            f"Unsupported file type: {suffix}. Supported formats are "
            f"{', '.join(sorted(SUPPORTED_FORMATS))} (and .doc after "
            "saving as .docx in Word)."
        )

    fmt = SUPPORTED_FORMATS[suffix]
    if fmt == "docx":
        content = _read_docx(p)
    elif fmt == "pdf":
        content = _read_pdf(p)
    else:
        content = _read_text_file(p)
    if not content.strip():
        raise RuntimeError(f"{p.name} appears to be empty.")
    return {"format": fmt, "content": content}


# ============================================================
# Persistence
# ============================================================

def list_resumes() -> List[Dict[str, Any]]:
    """Return all resumes ordered by name."""
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM resumes ORDER BY name COLLATE NOCASE"
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def get_resume(resume_id: int) -> Optional[Dict[str, Any]]:
    conn = db.get_connection()
    try:
        cur = conn.execute("SELECT * FROM resumes WHERE id = ?", (resume_id,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_resume_by_name(name: str) -> Optional[Dict[str, Any]]:
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM resumes WHERE name = ? COLLATE NOCASE", (name,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_resume(
    name: str,
    *,
    content: str = "",
    source_path: Optional[str] = None,
    source_format: Optional[str] = None,
) -> int:
    name = name.strip()
    if not name:
        raise ValueError("Resume name cannot be empty")
    if get_resume_by_name(name):
        raise ValueError(f"A resume named {name!r} already exists")
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO resumes (name, source_path, source_format, "
            "content, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, source_path, source_format, content, now),
        )
        conn.commit()
        log.info("Created resume id=%d name=%r format=%s",
                 cur.lastrowid, name, source_format)
        return cur.lastrowid
    finally:
        conn.close()


def update_resume_content(resume_id: int, content: str) -> None:
    """Save edits the user made on the Resume tab."""
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE resumes SET content = ?, updated_at = ? WHERE id = ?",
            (content, now, resume_id),
        )
        conn.commit()
    finally:
        conn.close()


def rename_resume(resume_id: int, new_name: str) -> None:
    new_name = new_name.strip()
    if not new_name:
        raise ValueError("Resume name cannot be empty")
    existing = get_resume_by_name(new_name)
    if existing and existing["id"] != resume_id:
        raise ValueError(f"A resume named {new_name!r} already exists")
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE resumes SET name = ?, updated_at = ? WHERE id = ?",
            (new_name, now, resume_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_resume(resume_id: int) -> None:
    log.info("Deleting resume id=%d", resume_id)
    conn = db.get_connection()
    try:
        conn.execute("DELETE FROM resumes WHERE id = ?", (resume_id,))
        conn.commit()
    finally:
        conn.close()


def import_resume_from_file(path: str, name: Optional[str] = None) -> int:
    """Parse a file and persist it. Returns the new resume id.

    If ``name`` is omitted, derives one from the filename stem. If a
    resume with that name already exists, appends a numeric suffix
    until we find an unused name -- so importing two CV.docx files in
    a row gives you ``CV`` and ``CV (2)`` rather than an error.
    """
    p = Path(path)
    parsed = parse_resume_file(str(p))
    chosen_name = (name or p.stem).strip() or "Untitled"
    final_name = chosen_name
    suffix = 2
    while get_resume_by_name(final_name):
        final_name = f"{chosen_name} ({suffix})"
        suffix += 1
    return create_resume(
        final_name,
        content=parsed["content"],
        source_path=str(p),
        source_format=parsed["format"],
    )


# ============================================================
# Google Docs
# ============================================================

# A Google Docs URL has the document id between /d/ and the next slash.
# We accept both /document/d/<id>/edit-style URLs and the bare-id form.
_GDOC_ID_RE = re.compile(r"/(?:document|d)/(?:d/)?([a-zA-Z0-9_-]{20,})")


def extract_gdoc_id(url_or_id: str) -> Optional[str]:
    """Pull a Google Docs document id out of a URL.

    Accepts:
      * https://docs.google.com/document/d/<id>/edit?...
      * https://docs.google.com/document/d/<id>
      * the bare 44-character id

    Returns ``None`` if nothing recognisable is found.
    """
    s = (url_or_id or "").strip()
    if not s:
        return None
    # Bare id: 20+ chars, only alphanum + _ + -
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", s):
        return s
    m = _GDOC_ID_RE.search(s)
    if m:
        return m.group(1)
    return None


def fetch_gdoc_text(url_or_id: str) -> str:
    """Fetch a Google Docs document as plain text via the export URL.

    Only works when the doc is shared as "Anyone with the link" -- the
    export endpoint refuses any other access without OAuth. Raises
    :class:`ValueError` for an unrecognisable URL and
    :class:`RuntimeError` for fetch / permission failures so the
    caller can surface a friendly message.
    """
    try:
        import requests  # local import: keeps base imports light
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "requests is not installed. Re-run install.bat."
        ) from exc

    doc_id = extract_gdoc_id(url_or_id)
    if not doc_id:
        raise ValueError(
            "That doesn't look like a Google Docs URL. Paste a link "
            "that looks like:\n\n"
            "  https://docs.google.com/document/d/<long-id>/edit"
        )
    export_url = (
        f"https://docs.google.com/document/d/{doc_id}/export?format=txt"
    )
    log.info("Fetching Google Doc via export endpoint: id=%s", doc_id)
    try:
        r = requests.get(export_url, timeout=30, allow_redirects=True)
    except Exception as exc:
        raise RuntimeError(
            f"Could not reach Google Docs: {exc}"
        ) from exc
    # The export endpoint redirects to a login page when the doc isn't
    # public, and serves text/html instead of text/plain in that case.
    content_type = (r.headers.get("content-type") or "").lower()
    if r.status_code != 200:
        raise RuntimeError(
            f"Google Docs returned HTTP {r.status_code}. The document "
            "may not be shared publicly. In Google Docs use Share → "
            "General access → Anyone with the link, then try again."
        )
    if "text/plain" not in content_type:
        raise RuntimeError(
            "Google Docs returned a sign-in page instead of the "
            "document. The document is probably not shared publicly. "
            "In Google Docs use Share → General access → Anyone with "
            "the link, then try again."
        )
    text = r.text
    if not text.strip():
        raise RuntimeError("The Google Doc appears to be empty.")
    # Google's export wraps lines with a UTF-8 BOM on the first line --
    # drop it.
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def import_resume_from_gdoc(
    url_or_id: str, name: Optional[str] = None
) -> int:
    """Fetch a Google Doc and persist it. Returns the new resume id."""
    content = fetch_gdoc_text(url_or_id)
    doc_id = extract_gdoc_id(url_or_id) or url_or_id
    chosen_name = (name or "Google Doc").strip() or "Google Doc"
    final_name = chosen_name
    suffix = 2
    while get_resume_by_name(final_name):
        final_name = f"{chosen_name} ({suffix})"
        suffix += 1
    return create_resume(
        final_name,
        content=content,
        source_path=f"https://docs.google.com/document/d/{doc_id}",
        source_format="gdoc",
    )
